from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.errors import ProblemError
from app.models import Artifact, Device, Job, JobCandidate, User
from app.routes.pairing import require_dev_user
from app.storage import move_to_job_dir

router = APIRouter(prefix="/api/v1/jobs", tags=["jobs"])

AWAITING_DEVICE_NOTE = "Latency and memory not yet measured; connect your device."


class CreateJobRequest(BaseModel):
    device_id: int
    model_upload_id: str
    dataset_upload_id: str
    limit_latency_ms: int
    limit_memory_mb: int
    limit_accuracy_drop: float


async def _get_user(db: AsyncSession, handle: str) -> User | None:
    return (await db.execute(select(User).where(User.handle == handle))).scalar_one_or_none()


@router.post("", status_code=201)
async def create_job(
    body: CreateJobRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    handle = request.headers.get("X-Dev-User", "").strip() or request.cookies.get("dev_user", "").strip()
    if not handle:
        raise ProblemError(401, "no_dev_user", "X-Dev-User header is required")
    user = await _get_user(db, handle)
    if user is None:
        raise ProblemError(404, "not_found", "User has no paired devices or uploads")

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
        status="pending",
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

    wakeup = getattr(request.app.state, "worker_wakeup", None)
    if wakeup is not None:
        wakeup.set()

    return {"job_id": job.id, "status": job.status}


@router.get("")
async def list_jobs(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    handle = request.headers.get("X-Dev-User", "").strip() or request.cookies.get("dev_user", "").strip()
    if not handle:
        raise ProblemError(401, "no_dev_user", "X-Dev-User header is required")
    user = await _get_user(db, handle)
    if user is None:
        return {"jobs": []}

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


@router.get("/{job_id}")
async def get_job_detail(
    job_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    handle = request.headers.get("X-Dev-User", "").strip() or request.cookies.get("dev_user", "").strip()
    if not handle:
        raise ProblemError(401, "no_dev_user", "X-Dev-User header is required")
    user = await _get_user(db, handle)
    if user is None:
        raise ProblemError(404, "job_not_found", "Job not found")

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

    return {
        "id": job.id,
        "device_id": job.device_id,
        "status": job.status,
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
        "note": (
            AWAITING_DEVICE_NOTE
            if any(c.status in ("pending", "running") for c in cands)
            else None
        ),
    }


@router.get("/{job_id}/candidates/{candidate_id}/download")
async def download_candidate(
    job_id: int,
    candidate_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> FileResponse:
    handle = request.headers.get("X-Dev-User", "").strip() or request.cookies.get("dev_user", "").strip()
    if not handle:
        raise ProblemError(401, "no_dev_user", "X-Dev-User header is required")
    user = await _get_user(db, handle)
    if user is None:
        raise ProblemError(404, "job_not_found", "Job not found")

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
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    handle = request.headers.get("X-Dev-User", "").strip() or request.cookies.get("dev_user", "").strip()
    if not handle:
        raise ProblemError(401, "no_dev_user", "X-Dev-User header is required")
    user = await _get_user(db, handle)
    if user is None:
        raise ProblemError(404, "job_not_found", "Job not found")

    job = (
        await db.execute(select(Job).where(Job.id == job_id, Job.owner_id == user.id))
    ).scalar_one_or_none()
    if job is None:
        raise ProblemError(404, "job_not_found", "Job not found")

    if job.status in ("pending", "running"):
        job.status = "cancelled"
        if job.finished_at is None:
            job.finished_at = datetime.now(UTC)
        await db.commit()

    return {"id": job.id, "status": job.status}
