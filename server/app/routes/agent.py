"""Endpoints for the agent on the user's computer, which holds a per-job scan token."""

from datetime import UTC, datetime
import hmac
import logging
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.errors import ProblemError
from app.logs import log_event
from app.models import Device, Job, JobCandidate, Report, User
from app.optimizer.rank import MENU, PREFERENCE_ORDER, PROGRESS_STAGES_BEFORE_CANDIDATES
from app.routes.jobs import ACTIVE_JOB_STATUSES
from app.security import hash_scan_token

router = APIRouter(prefix="/api/v1/agent/jobs", tags=["agent"])
logger = logging.getLogger(__name__)

# step -> (progress number, label shown on the job page). "building" depends on the recipe.
_STEPS = {
    "waiting": (0, "waiting for another test on your computer"),
    "validating": (0, "validating dataset images"),
    "baseline": (1, "measuring baseline fp32 accuracy"),
    "scanning": (2, "running layer sensitivity scan"),
    "building": (PROGRESS_STAGES_BEFORE_CANDIDATES, "building and measuring candidates"),
}


class ProgressRequest(BaseModel):
    step: Literal["waiting", "validating", "baseline", "scanning", "building"]
    recipe: Literal[tuple(MENU)] | None = None


async def _resolve_scan_job(
    request: Request, db: AsyncSession, job_id: int, *, lock: bool = False
) -> Job:
    """The job this request's token belongs to, refusing anything else. Marks the computer as seen."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    query = select(Job).where(Job.id == job_id)
    if lock:  # for requests that change the job: a cancel cannot slip in between
        query = query.with_for_update()
    job = (await db.execute(query)).scalar_one_or_none()
    # An unknown job is compared too, so it looks exactly like a wrong token.
    stored = (job.scan_token_hash if job is not None else None) or bytes(32)
    matches = hmac.compare_digest(hash_scan_token(token.strip()), stored)
    if job is None or scheme.lower() != "bearer" or not matches:
        raise ProblemError(401, "invalid_scan_token", "Invalid scan token")

    now = datetime.now(UTC)
    if job.scan_token_expires_at is None or job.scan_token_expires_at <= now:
        raise ProblemError(401, "scan_token_expired", "This link has expired; press Start again")
    if job.status not in ACTIVE_JOB_STATUSES:
        raise ProblemError(409, "job_not_active", "This test has already finished")
    job.scan_last_seen_at = now
    return job


async def _device_ram_available_mb(db: AsyncSession, device_id: int) -> float | None:
    """Free RAM from the Pi's latest report, which decides what is worth building."""
    body = (
        await db.execute(
            select(Report.body)
            .where(Report.device_id == device_id)
            .order_by(desc(Report.created_at), desc(Report.id))
            .limit(1)
        )
    ).scalar_one_or_none()
    return body.get("device", {}).get("ram_available_mb") if body else None


@router.get("/{job_id}")
async def get_scan_job(job_id: int, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    job = await _resolve_scan_job(request, db, job_id)
    cfg = request.app.state.settings
    email = (await db.execute(select(User.email).where(User.id == job.owner_id))).scalar_one()
    device_name = (await db.execute(select(Device.name).where(Device.id == job.device_id))).scalar_one()
    candidates = (
        await db.execute(
            select(JobCandidate).where(JobCandidate.job_id == job.id).order_by(JobCandidate.id.asc())
        )
    ).scalars().all()
    response = {
        "account_email": email,
        "device_name": device_name,
        "preprocess_mode": job.preprocess_mode,
        "ram_available_mb": await _device_ram_available_mb(db, job.device_id),
        "max_model_bytes": cfg.max_model_upload_bytes,
        "max_inputs_bytes": cfg.max_inputs_upload_bytes,
        "inputs_uploaded": (cfg.artifact_dir / str(job.id) / "inputs.npy").exists(),
        "candidates": [
            {"recipe": c.recipe, "status": c.status, "uploaded": c.artifact_path is not None}
            for c in candidates
        ],
    }
    await db.commit()
    return response


@router.post("/{job_id}/progress")
async def report_progress(
    job_id: int,
    body: ProgressRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Also the computer's check-in: it repeats the current step every minute."""
    job = await _resolve_scan_job(request, db, job_id, lock=True)
    first = job.status == "pending"
    number, label = _STEPS[body.step]
    if body.step == "building" and body.recipe is not None:
        number += PREFERENCE_ORDER.index(body.recipe)
        label = f"building and measuring {body.recipe}"
    job.status = "running"
    job.progress_current = max(job.progress_current, number)
    job.progress_label = label
    await db.commit()
    if first:
        log_event(logger, logging.INFO, "scan_started", "Computer started preparing the job", job_id=job.id)
    return {"id": job.id, "status": job.status}
