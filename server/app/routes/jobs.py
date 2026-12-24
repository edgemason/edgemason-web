from datetime import UTC, datetime, timedelta
import hashlib
import json
import logging
import math
from pathlib import Path
import re

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.db import get_db
from app.errors import ProblemError, rate_limited
from app.logs import log_event
from app.models import Artifact, Device, Job, JobCandidate, User
from app.optimizer.dataset import VALID_PREPROCESS_MODES
from app.optimizer.job_events import log_job_finished
from app.storage import move_to_job_dir, safe_unlink

router = APIRouter(prefix="/api/v1/jobs", tags=["jobs"])
logger = logging.getLogger(__name__)

AWAITING_DEVICE_NOTE = "Latency and memory not yet measured; connect your device."


class CreateJobRequest(BaseModel):
    device_id: int
    model_upload_id: str
    dataset_upload_id: str
    limit_latency_ms: int
    limit_memory_mb: int
    limit_accuracy_drop: float
    preprocess_mode: str = "imagenet_meanstd"


_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


@router.post("", status_code=201)
async def create_job(
    body: CreateJobRequest,
    request: Request,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    cfg = request.app.state.settings
    now = datetime.now(UTC)

    # Serialize job creation per user (R11).
    await db.execute(select(User.id).where(User.id == user.id).with_for_update())

    idem_key = request.headers.get("Idempotency-Key")
    fingerprint: str | None = None
    if idem_key is not None:
        if not _IDEMPOTENCY_KEY_RE.fullmatch(idem_key):
            raise ProblemError(
                400,
                "invalid_idempotency_key",
                "Idempotency-Key must be 1-128 characters of [A-Za-z0-9_-]",
            )
        canonical = json.dumps(body.model_dump(), sort_keys=True, separators=(",", ":"))
        fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        existing = (
            await db.execute(
                select(Job)
                .where(
                    Job.owner_id == user.id,
                    Job.idempotency_key == idem_key,
                    Job.created_at > now - timedelta(hours=24),  # 24 h idempotency window
                )
                .order_by(Job.created_at.desc(), Job.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing is not None:
            if existing.idempotency_fingerprint == fingerprint:
                await db.commit()
                return JSONResponse(
                    status_code=200,
                    content={"job_id": existing.id, "status": existing.status},
                )
            raise ProblemError(
                422,
                "idempotency_key_reused",
                "Idempotency-Key was already used with a different request body",
            )

    if cfg.rate_limit_enabled:
        active_count = (
            await db.execute(
                select(func.count())
                .select_from(Job)
                .where(Job.owner_id == user.id, Job.status.in_(["pending", "running"]))
            )
        ).scalar_one()
        if active_count >= cfg.quota_active_jobs:
            raise rate_limited(
                "too_many_active_jobs",
                "Too many active jobs; wait for a job to finish",
                30,
            )

        daily_times = (
            await db.execute(
                select(Job.created_at)
                .where(Job.owner_id == user.id, Job.created_at > now - timedelta(hours=24))  # defines "per day" quota window
                .order_by(Job.created_at.asc())
            )
        ).scalars().all()
        if len(daily_times) >= cfg.quota_jobs_per_day:
            retry_after = max(
                1,
                math.ceil((daily_times[0] + timedelta(hours=24) - now).total_seconds()),
            )
            raise rate_limited(
                "job_daily_limit",
                f"Daily job limit reached; try again in {retry_after}s",
                retry_after,
            )

    if body.preprocess_mode not in VALID_PREPROCESS_MODES:
        raise ProblemError(
            400,
            "invalid_preprocess_mode",
            f"preprocess_mode must be one of: {', '.join(VALID_PREPROCESS_MODES)}",
        )

    device = (
        await db.execute(
            select(Device).where(Device.id == body.device_id, Device.owner_id == user.id)
        )
    ).scalar_one_or_none()
    if device is None:
        raise ProblemError(404, "device_not_found", "Device not found")

    model_art = (
        await db.execute(
            select(Artifact).where(
                Artifact.upload_id == body.model_upload_id,
                Artifact.owner_id == user.id,
                Artifact.kind == "model",
            )
        )
    ).scalar_one_or_none()
    if model_art is None:
        raise ProblemError(404, "upload_not_found", "Model upload not found")

    dataset_art = (
        await db.execute(
            select(Artifact).where(
                Artifact.upload_id == body.dataset_upload_id,
                Artifact.owner_id == user.id,
                Artifact.kind == "dataset",
            )
        )
    ).scalar_one_or_none()
    if dataset_art is None:
        raise ProblemError(404, "upload_not_found", "Dataset upload not found")

    job = Job(
        owner_id=user.id,
        device_id=device.id,
        model_path=model_art.path,
        dataset_path=dataset_art.path,
        limit_latency_ms=body.limit_latency_ms,
        limit_memory_mb=body.limit_memory_mb,
        limit_accuracy_drop=body.limit_accuracy_drop,
        preprocess_mode=body.preprocess_mode,
        status="pending",
        idempotency_key=idem_key,
        idempotency_fingerprint=fingerprint,
    )
    db.add(job)
    await db.flush()

    artifact_dir = request.app.state.settings.artifact_dir
    moved_model = move_to_job_dir(artifact_dir, job.id, Path(model_art.path), "input.onnx")
    moved_dataset = move_to_job_dir(artifact_dir, job.id, Path(dataset_art.path), "dataset.zip")
    job.model_path = str(moved_model)
    job.dataset_path = str(moved_dataset)

    await db.delete(model_art)
    await db.delete(dataset_art)
    await db.commit()
    log_event(
        logger,
        logging.INFO,
        "job_created",
        "Job created",
        job_id=job.id,
        user_id=user.id,
        device_id=device.id,
        preprocess_mode=job.preprocess_mode,
    )

    wakeup = getattr(request.app.state, "worker_wakeup", None)
    if wakeup is not None:
        wakeup.set()

    return {"job_id": job.id, "status": job.status}


@router.get("")
async def list_jobs(
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> dict:

    jobs = (
        await db.execute(
            select(Job)
            .where(Job.owner_id == user.id)
            .order_by(desc(Job.created_at), desc(Job.id))
        )
    ).scalars().all()

    return {
        "jobs": [
            {
                "id": j.id,
                "status": j.status,
                "device_id": j.device_id,
                "progress": {
                    "current": j.progress_current,
                    "total": j.progress_total,
                    "label": j.progress_label,
                },
                "created_at": j.created_at.isoformat(),
                "finished_at": j.finished_at.isoformat() if j.finished_at else None,
            }
            for j in jobs
        ]
    }


def compute_device_alert(
    now: datetime,
    job: Job,
    cands: list[JobCandidate],
    device_last_seen_at: datetime | None,
    other_running_cands: list[JobCandidate],
    *,
    benchmark_silent_after_s: int = 20 * 60,
    device_offline_after_s: int = 3 * 60,
) -> dict[str, str | int | None] | None:
    if job.status != "running":
        return None

    running_on_pi = [
        c
        for c in cands
        if c.status == "running" and c.artifact_path is not None and c.benchmark_started_at is not None
    ]
    if running_on_pi:
        cand = running_on_pi[0]
        assert cand.benchmark_started_at is not None
        ref = (
            max(cand.benchmark_started_at, device_last_seen_at)
            if device_last_seen_at is not None
            else cand.benchmark_started_at
        )
        silent_s = max(0, int((now - ref).total_seconds()))
        if silent_s > benchmark_silent_after_s:
            return {"kind": "benchmark_silent", "silent_for_s": silent_s}
        return None

    for other in other_running_cands:
        if (
            other.status == "running"
            and other.artifact_path is not None
            and other.benchmark_started_at is not None
            and (now - other.benchmark_started_at).total_seconds() <= benchmark_silent_after_s
        ):
            return None

    has_waiting_artifact = any(c.status == "pending" and c.artifact_path is not None for c in cands)
    if has_waiting_artifact:
        if device_last_seen_at is None:
            return {"kind": "device_offline", "silent_for_s": None}
        offline_s = max(0, int((now - device_last_seen_at).total_seconds()))
        if offline_s > device_offline_after_s:
            return {"kind": "device_offline", "silent_for_s": offline_s}

    return None


@router.get("/{job_id}")
async def get_job_detail(
    job_id: int,
    user: CurrentUser,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:

    job = (
        await db.execute(select(Job).where(Job.id == job_id, Job.owner_id == user.id))
    ).scalar_one_or_none()
    if job is None:
        raise ProblemError(404, "job_not_found", "Job not found")

    cands = (
        await db.execute(
            select(JobCandidate)
            .where(JobCandidate.job_id == job.id)
            .order_by(JobCandidate.id.asc())
        )
    ).scalars().all()

    device_last_seen_at = (
        await db.execute(select(Device.last_seen_at).where(Device.id == job.device_id))
    ).scalar_one_or_none()
    other_running_cands = list(
        (
            await db.execute(
                select(JobCandidate)
                .join(Job, Job.id == JobCandidate.job_id)
                .where(
                    Job.device_id == job.device_id,
                    JobCandidate.job_id != job.id,
                    JobCandidate.status == "running",
                    JobCandidate.artifact_path.is_not(None),
                    JobCandidate.benchmark_started_at.is_not(None),
                )
            )
        )
        .scalars()
        .all()
    )
    cfg = request.app.state.settings
    device_alert = compute_device_alert(
        datetime.now(UTC),
        job,
        list(cands),
        device_last_seen_at,
        other_running_cands,
        benchmark_silent_after_s=cfg.benchmark_silent_after_min * 60,
        device_offline_after_s=cfg.device_offline_after_min * 60,
    )

    return {
        "id": job.id,
        "device_id": job.device_id,
        "status": job.status,
        "preprocess_mode": job.preprocess_mode,
        "progress_current": job.progress_current,
        "progress_total": job.progress_total,
        "progress_label": job.progress_label,
        "limits": {
            "latency_ms": job.limit_latency_ms,
            "memory_mb": job.limit_memory_mb,
            "accuracy_drop": job.limit_accuracy_drop,
        },
        "candidates": [
            {
                "id": c.id,
                "recipe": c.recipe,
                "status": c.status,
                "accuracy": c.accuracy,
                "accuracy_top5": c.accuracy_top5,
                "accuracy_drop": c.accuracy_drop,
                "latency_p50_ms": c.latency_p50_ms,
                "memory_peak_mb": c.memory_peak_mb,
                "download_url": (
                    f"/api/v1/jobs/{job.id}/candidates/{c.id}/download"
                    if c.status == "completed" and c.artifact_path
                    else None
                ),
                "skip_reason": c.skip_reason,
                "failure_reason": c.failure_reason,
            }
            for c in cands
        ],
        "winner_id": job.winner_candidate_id,
        "winner_candidate_id": job.winner_candidate_id,
        "winner_recipe": job.winner_recipe,
        "failure_reason": job.failure_reason,
        "device_alert": device_alert,
        "note": (
            AWAITING_DEVICE_NOTE
            if job.status in ("pending", "running")
            and any(c.status in ("pending", "running") for c in cands)
            else None
        ),
    }


@router.get("/{job_id}/candidates/{candidate_id}/download")
async def download_candidate(
    job_id: int,
    candidate_id: int,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> FileResponse:

    row = (
        await db.execute(
            select(JobCandidate)
            .join(Job, Job.id == JobCandidate.job_id)
            .where(
                Job.id == job_id,
                Job.owner_id == user.id,
                JobCandidate.id == candidate_id,
            )
        )
    ).scalar_one_or_none()
    if row is None or not row.artifact_path:
        raise ProblemError(404, "candidate_not_found", "Candidate artifact not found")

    path = Path(row.artifact_path)
    if not path.exists():
        raise ProblemError(404, "candidate_not_found", "Candidate artifact file missing")

    return FileResponse(
        path=path,
        media_type="application/octet-stream",
        filename=f"{row.recipe}.onnx",
    )


@router.post("/{job_id}/cancel")
async def cancel_job(
    job_id: int,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> dict:

    job = (
        await db.execute(
            select(Job).where(Job.id == job_id, Job.owner_id == user.id).with_for_update()
        )
    ).scalar_one_or_none()
    if job is None:
        raise ProblemError(404, "job_not_found", "Job not found")

    if job.status in ("pending", "running"):
        was_pending = job.status == "pending"
        job.status = "cancelled"
        job.progress_label = "cancelled by user"
        if job.finished_at is None:
            job.finished_at = datetime.now(UTC)
        ds_to_unlink: str | None = None
        if was_pending and job.dataset_path is not None:
            ds_to_unlink = job.dataset_path
            job.dataset_path = None
        await db.commit()
        if ds_to_unlink is not None:
            safe_unlink(ds_to_unlink)
        cands = (
            await db.execute(select(JobCandidate).where(JobCandidate.job_id == job.id))
        ).scalars().all()
        log_job_finished(job, cands)

    return {"id": job.id, "status": job.status}
