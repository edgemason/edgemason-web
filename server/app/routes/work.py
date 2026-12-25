from datetime import UTC, datetime
import logging
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cleanup import ACTIVE_JOB_STATUSES, job_ended
from app.db import get_db
from app.errors import ProblemError, rate_limited
from app.logs import log_event
from app.models import Device, Job, JobCandidate
from app.ratelimit import check, device_key
from app.optimizer.inputs import build_inputs_pack
from app.optimizer.rank import finalize_if_done
from app.routes.reports import _extract_bearer_token
from app.security import hash_device_token

router = APIRouter(prefix="/api/v1", tags=["work"])
logger = logging.getLogger(__name__)

MAX_CANDIDATE_RETRIES = 3  # first run + 3 retries = 4 attempts max before skipping


async def _recover_dead_candidates(
    db: AsyncSession, device_id: int, now: datetime, artifact_dir: Path
) -> None:
    job_ids = list(
        (
            await db.execute(
                select(Job.id)
                .join(JobCandidate, JobCandidate.job_id == Job.id)
                .where(
                    Job.device_id == device_id,
                    Job.status == "running",
                    JobCandidate.status == "running",
                    JobCandidate.artifact_path.is_not(None),
                    JobCandidate.benchmark_started_at.is_not(None),
                )
                .distinct()
                .order_by(Job.id.asc())
            )
        )
        .scalars()
        .all()
    )
    if not job_ids:
        return

    # Lock order: job rows first in id order, then candidate rows in id order.
    jobs = {
        j.id: j
        for j in (
            await db.execute(
                select(Job)
                .where(Job.id.in_(job_ids))
                .order_by(Job.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    }
    cands = list(
        (
            await db.execute(
                select(JobCandidate)
                .where(
                    JobCandidate.job_id.in_(job_ids),
                    JobCandidate.status == "running",
                    JobCandidate.artifact_path.is_not(None),
                    JobCandidate.benchmark_started_at.is_not(None),
                )
                .order_by(JobCandidate.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )

    events_to_log: list[tuple[str, str, dict]] = []
    dropped_job_ids: set[int] = set()
    for cand in cands:
        job = jobs.get(cand.job_id)
        if job is None or job.device_id != device_id or job.status != "running":
            continue
        if cand.retry_count < MAX_CANDIDATE_RETRIES:
            cand.status = "pending"
            cand.retry_count += 1
            cand.benchmark_started_at = None
            events_to_log.append(
                (
                    "candidate_requeued",
                    f"Requeued dead candidate {cand.recipe} (retry {cand.retry_count})",
                    {
                        "job_id": cand.job_id,
                        "candidate_id": cand.id,
                        "device_id": device_id,
                        "recipe": cand.recipe,
                        "retry_count": cand.retry_count,
                    },
                )
            )
        else:
            cand.status = "skipped"
            cand.skip_reason = "device_stopped_responding"
            cand.finished_at = now
            dropped_job_ids.add(cand.job_id)
            events_to_log.append(
                (
                    "candidate_dropped",
                    f"Dropped dead candidate {cand.recipe} after {cand.retry_count} retries",
                    {
                        "job_id": cand.job_id,
                        "candidate_id": cand.id,
                        "device_id": device_id,
                        "recipe": cand.recipe,
                        "retry_count": cand.retry_count,
                    },
                )
            )

    finished_to_log: list[tuple[Job, list[JobCandidate]]] = []
    for jid in sorted(dropped_job_ids):
        fin_job, fin_cands, became_final = await finalize_if_done(db, jid)
        if became_final and fin_job is not None:
            finished_to_log.append((fin_job, fin_cands))

    await db.commit()

    for ev_name, msg, fields in events_to_log:
        log_event(logger, logging.WARNING, ev_name, msg, **fields)
    for fin_job, fin_cands in finished_to_log:
        job_ended(artifact_dir, fin_job, fin_cands)


class MeasurementRequest(BaseModel):
    status: Literal["completed", "failed"]
    p50_ms: float | None = None
    p95_ms: float | None = None
    peak_memory_mb: float | None = None
    benchmark_runs: int | None = None
    warmup_runs: int | None = None
    agent_version: str | None = None
    bench_version: str | None = None
    failure_reason: str | None = None
    detail: str | None = None


async def _resolve_device(
    request: Request,
    db: AsyncSession,
    expected_device_id: int | None = None,
) -> Device:
    raw_token = _extract_bearer_token(request)
    token_hash = hash_device_token(raw_token)
    stmt = select(Device).where(
        Device.device_token_hash == token_hash,
        Device.revoked_at.is_(None),
    )
    device = (await db.execute(stmt)).scalar_one_or_none()
    if device is None:
        raise ProblemError(401, "invalid_token", "Invalid device token")
    if expected_device_id is not None and device.id != expected_device_id:
        raise ProblemError(401, "invalid_token", "Device token does not match device_id")
    return device


async def _resolve_device_job(
    request: Request,
    db: AsyncSession,
    job_id: int,
) -> tuple[Device, Job]:
    device = await _resolve_device(request, db)
    job = (
        await db.execute(
            select(Job).where(Job.id == job_id, Job.device_id == device.id)
        )
    ).scalar_one_or_none()
    if job is None:
        raise ProblemError(401, "invalid_token", "Device is not assigned to this job")
    return device, job


@router.get("/devices/{device_id}/work")
async def fetch_work(
    device_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> Response:
    device = await _resolve_device(request, db, expected_device_id=device_id)
    cfg = request.app.state.settings
    dec = check(
        request,
        "work",
        "device",
        str(device.id),
        device_key("work", device.id),
        cfg.rl_work_per_min,
        60,
    )
    if not dec.allowed:
        raise rate_limited(
            "rate_limited",
            f"Too many work polling requests; try again in {dec.retry_after}s",
            dec.retry_after,
        )

    now = datetime.now(UTC)
    device.last_seen_at = now
    await _recover_dead_candidates(db, device.id, now, cfg.artifact_dir)

    stmt = (
        select(JobCandidate, Job)
        .join(Job, Job.id == JobCandidate.job_id)
        .where(
            Job.device_id == device.id,
            Job.status == "running",
            JobCandidate.status == "pending",
            JobCandidate.artifact_path.is_not(None),
        )
        .order_by(Job.created_at.asc(), JobCandidate.id.asc())
        .limit(1)
        .with_for_update(of=JobCandidate, skip_locked=True)
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        await db.commit()
        return Response(status_code=204)

    cand, job = row
    cand.status = "running"
    cand.benchmark_started_at = now

    artifact_dir = request.app.state.settings.artifact_dir
    inputs_path = artifact_dir / str(job.id) / "inputs.npy"
    if not inputs_path.exists():
        has_source = (
            (job.dataset_path and Path(job.dataset_path).exists())
            or (artifact_dir / str(job.id) / "_samples_cache" / "eval_tensors.npy").exists()
        )
        if has_source:
            await build_inputs_pack(job.id, db, artifact_dir)

    await db.commit()

    return JSONResponse(
        status_code=200,
        content={
            "job_id": job.id,
            "candidate_id": cand.id,
            "recipe": cand.recipe,
            "artifact_url": f"/api/v1/jobs/{job.id}/candidates/{cand.id}/artifact",
            "inputs_url": f"/api/v1/jobs/{job.id}/inputs",
            "timeout_s": 600,
        },
    )


@router.get("/jobs/{job_id}/candidates/{candidate_id}/artifact")
async def download_work_artifact(
    job_id: int,
    candidate_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> FileResponse:
    await _resolve_device_job(request, db, job_id)
    cand = (
        await db.execute(
            select(JobCandidate).where(
                JobCandidate.id == candidate_id,
                JobCandidate.job_id == job_id,
            )
        )
    ).scalar_one_or_none()
    if cand is None or not cand.artifact_path:
        raise ProblemError(404, "candidate_not_found", "Candidate artifact not found")
    path = Path(cand.artifact_path)
    if not path.exists():
        raise ProblemError(404, "candidate_not_found", "Candidate artifact file missing")
    return FileResponse(
        path=path,
        media_type="application/octet-stream",
        filename=f"{cand.recipe}.onnx",
    )


@router.get("/jobs/{job_id}/inputs")
async def download_work_inputs(
    job_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> FileResponse:
    await _resolve_device_job(request, db, job_id)
    artifact_dir = request.app.state.settings.artifact_dir
    inputs_path = artifact_dir / str(job_id) / "inputs.npy"
    if not inputs_path.exists():
        try:
            inputs_path = await build_inputs_pack(job_id, db, artifact_dir)
        except FileNotFoundError as exc:
            raise ProblemError(404, "inputs_not_found", str(exc)) from exc
    return FileResponse(
        path=inputs_path,
        media_type="application/octet-stream",
        filename="inputs.npy",
    )


@router.post("/jobs/{job_id}/candidates/{candidate_id}/measurement", status_code=202)
async def upload_measurement(
    job_id: int,
    candidate_id: int,
    body: MeasurementRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    device, job = await _resolve_device_job(request, db, job_id)
    now = datetime.now(UTC)
    device.last_seen_at = now

    # Lock order: job row first, then candidate row.
    job_status = (
        await db.execute(select(Job.status).where(Job.id == job.id).with_for_update())
    ).scalar_one()

    cand = (
        await db.execute(
            select(JobCandidate)
            .where(JobCandidate.id == candidate_id, JobCandidate.job_id == job.id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if cand is None:
        raise ProblemError(404, "candidate_not_found", "Candidate not found")

    # Cleanup drops the model of a job that ended long ago; such a result has nothing to keep.
    cleaned_up = job_status not in ACTIVE_JOB_STATUSES and cand.artifact_path is None
    if cand.status != "running" or cleaned_up:
        raise ProblemError(409, "stale_measurement", "Candidate is not currently running")

    if body.status == "completed":
        cand.status = "completed"
        cand.latency_p50_ms = body.p50_ms
        cand.memory_peak_mb = body.peak_memory_mb
        cand.benchmark_runs = body.benchmark_runs
        cand.warmup_runs = body.warmup_runs
        cand.agent_version = body.agent_version
        cand.bench_version = body.bench_version
        cand.finished_at = now
    else:
        cand.status = "failed"
        cand.failure_reason = body.failure_reason or "bench_crash"
        cand.finished_at = now

    locked_job, all_cands, became_final = await finalize_if_done(db, job.id)

    await db.commit()
    if became_final:
        job_ended(request.app.state.settings.artifact_dir, locked_job, all_cands)
    return JSONResponse(status_code=202, content={"stored": True})
