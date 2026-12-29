from datetime import UTC, datetime, timedelta
import hashlib
import json
import logging
import math
import re

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_version import EXPECTED_AGENT_VERSION, is_older
from app.auth import CurrentUser
from app.cleanup import job_ended
from app.config import Settings
from app.db import get_db
from app.errors import ProblemError, rate_limited
from app.logs import log_event
from app.models import Device, Job, JobCandidate, User
from app.jobs.rank import MENU, PROGRESS_STAGES_BEFORE_CANDIDATES
from app.jobs.state import ACTIVE_JOB_STATUSES, is_scan_complete
from app.security import generate_scan_token, hash_scan_token
from app.storage import download_if_stored

router = APIRouter(prefix="/api/v1/jobs", tags=["jobs"])
logger = logging.getLogger(__name__)

AWAITING_DEVICE_NOTE = "Latency and memory not yet measured; connect your device."
SCAN_TOKEN_LIFETIME = timedelta(hours=24)
# How the computer may prepare images. Must match the pipeline's list.
VALID_PREPROCESS_MODES = ("zero_to_one", "imagenet_meanstd", "symmetric", "caffe", "raw_0_255")


class CreateJobRequest(BaseModel):
    device_id: int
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
                .where(Job.owner_id == user.id, Job.status.in_(ACTIVE_JOB_STATUSES))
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

    job = Job(
        owner_id=user.id,
        device_id=device.id,
        limit_latency_ms=body.limit_latency_ms,
        limit_memory_mb=body.limit_memory_mb,
        limit_accuracy_drop=body.limit_accuracy_drop,
        preprocess_mode=body.preprocess_mode,
        status="pending",
        progress_total=PROGRESS_STAGES_BEFORE_CANDIDATES + len(MENU),
        idempotency_key=idem_key,
        idempotency_fingerprint=fingerprint,
    )
    db.add(job)
    await db.flush()
    db.add_all(JobCandidate(job_id=job.id, recipe=recipe, status="pending") for recipe in MENU)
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

    return {"job_id": job.id, "status": job.status}


@router.post("/{job_id}/scan-token")
async def create_scan_token(
    job_id: int,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Issue the token the user's computer works with. It replaces the previous one at once."""
    job = (
        await db.execute(
            select(Job).where(Job.id == job_id, Job.owner_id == user.id).with_for_update()
        )
    ).scalar_one_or_none()
    if job is None:
        raise ProblemError(404, "job_not_found", "Job not found")
    if job.status not in ACTIVE_JOB_STATUSES:
        raise ProblemError(409, "job_not_active", "This test has already finished")
    candidates = (
        await db.execute(select(JobCandidate).where(JobCandidate.job_id == job.id))
    ).scalars().all()
    if is_scan_complete(list(candidates)):
        raise ProblemError(409, "scan_already_complete", "Your computer has already sent everything")

    token = generate_scan_token()
    expires_at = datetime.now(UTC) + SCAN_TOKEN_LIFETIME
    job.scan_token_hash = hash_scan_token(token)
    job.scan_token_expires_at = expires_at
    await db.commit()
    log_event(logger, logging.INFO, "scan_token_issued", "Scan token issued", job_id=job.id, user_id=user.id)
    return {"token": token, "expires_at": expires_at.isoformat()}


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


def compute_scan_state(
    now: datetime,
    job: Job,
    cands: list[JobCandidate],
    *,
    silent_after_s: int = Settings.scan_silent_after_min * 60,
) -> dict[str, str | int] | None:
    """Where the computer's part of the job is. The first matching rule wins."""
    if job.status not in ACTIVE_JOB_STATUSES:
        return None
    if is_scan_complete(cands):
        return {"state": "complete"}
    if job.scan_token_expires_at is not None and job.scan_token_expires_at <= now:
        return {"state": "link_expired"}
    if job.status == "pending":
        return {"state": "not_started"}
    if job.scan_last_seen_at is not None:
        silent_s = int((now - job.scan_last_seen_at).total_seconds())
        if silent_s > silent_after_s:
            return {"state": "silent", "silent_for_s": silent_s}
    return {"state": "in_progress"}


async def _outdated_agents(
    db: AsyncSession, owner_id: int, pi_version: str | None
) -> list[dict[str, str]]:
    """The user's agents that are older than this server expects.

    Both are as of now, not as of this test, so updating clears the notice everywhere. The
    computer is the one that last worked on any of the user's tests.
    """
    computer_version = (
        await db.execute(
            select(Job.scan_agent_version)
            .where(Job.owner_id == owner_id, Job.scan_last_seen_at.is_not(None))
            .order_by(Job.scan_last_seen_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return [
        {"agent": agent, "version": version}
        for agent, version in (("computer", computer_version), ("pi", pi_version))
        if is_older(version)
    ]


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

    device_last_seen_at, pi_version = (
        await db.execute(
            select(Device.last_seen_at, Device.agent_version).where(Device.id == job.device_id)
        )
    ).one()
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
        "expected_agent_version": EXPECTED_AGENT_VERSION,
        "outdated_agents": await _outdated_agents(db, user.id, pi_version),
        "scan": compute_scan_state(
            datetime.now(UTC), job, list(cands), silent_after_s=cfg.scan_silent_after_min * 60
        ),
        "note": (
            AWAITING_DEVICE_NOTE
            if job.status in ACTIVE_JOB_STATUSES
            and any(c.status in ("pending", "running") for c in cands)
            else None
        ),
    }


@router.get("/{job_id}/candidates/{candidate_id}/download")
async def download_candidate(
    job_id: int,
    candidate_id: int,
    request: Request,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> Response:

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

    await db.commit()  # no transaction held while the storage answers
    return await download_if_stored(
        request.app.state.storage,
        row.artifact_path,
        f"{row.recipe}.onnx",
        missing=ProblemError(404, "candidate_not_found", "Candidate artifact file missing"),
    )


@router.post("/{job_id}/cancel")
async def cancel_job(
    job_id: int,
    user: CurrentUser,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:

    job = (
        await db.execute(
            select(Job).where(Job.id == job_id, Job.owner_id == user.id).with_for_update()
        )
    ).scalar_one_or_none()
    if job is None:
        raise ProblemError(404, "job_not_found", "Job not found")

    if job.status in ACTIVE_JOB_STATUSES:
        job.status = "cancelled"
        job.progress_label = "cancelled by user"
        if job.finished_at is None:
            job.finished_at = datetime.now(UTC)
        await db.commit()
        cands = (
            await db.execute(select(JobCandidate).where(JobCandidate.job_id == job.id))
        ).scalars().all()
        await job_ended(request.app.state.storage, job, cands)

    return {"id": job.id, "status": job.status}
