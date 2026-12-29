"""Endpoints for the agent on the user's computer, which holds a per-job scan token."""

from datetime import UTC, datetime
import hmac
import logging
import math
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_version import EXPECTED_AGENT_VERSION, reported_version
from app.cleanup import job_ended
from app.db import get_db
from app.errors import ProblemError
from app.logs import log_event
from app.models import Device, Job, JobCandidate, Report, User
from app.jobs.rank import (
    MENU,
    PREFERENCE_ORDER,
    PROGRESS_STAGES_BEFORE_CANDIDATES,
    finalize_if_done,
)
from app.jobs.state import ACTIVE_JOB_STATUSES, is_scan_complete, mark_failed
from app.security import hash_scan_token
from app.storage import (
    Storage,
    StorageUnavailable,
    inputs_key,
    model_key,
    safe_unlink,
    stream_upload_to_tmp,
)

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


class OutcomeRequest(BaseModel):
    status: Literal["skipped", "failed"]
    reason: str = Field(min_length=1)


class FailRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


async def _resolve_scan_job(
    request: Request, db: AsyncSession, job_id: int, *, lock: bool = False
) -> Job:
    """The job this request's token belongs to, refusing anything else. Marks the computer as seen."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    # populate_existing: an upload checks twice in one session, and must see a cancel made between.
    query = select(Job).where(Job.id == job_id).execution_options(populate_existing=True)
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
    job.scan_agent_version = reported_version(request.headers)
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
        "expected_agent_version": EXPECTED_AGENT_VERSION,
        "device_name": device_name,
        "preprocess_mode": job.preprocess_mode,
        "ram_available_mb": await _device_ram_available_mb(db, job.device_id),
        "max_model_bytes": cfg.max_model_upload_bytes,
        "max_inputs_bytes": cfg.max_inputs_upload_bytes,
        "candidates": [
            {"recipe": c.recipe, "status": c.status, "uploaded": c.artifact_path is not None}
            for c in candidates
        ],
    }
    # Ends the lock on the job row (it was marked as seen) before the storage is asked.
    await db.commit()
    response["inputs_uploaded"] = await request.app.state.storage.exists(inputs_key(job))
    return response


def _mark_running(job: Job) -> bool:
    """The Pi gets work only from running jobs. True if this call started the job.

    Uploads start it too: losing a progress call must not leave the job unable to finish.
    """
    first = job.status == "pending"
    job.status = "running"
    return first


def _log_started(job: Job) -> None:
    log_event(logger, logging.INFO, "scan_started", "Computer started preparing the job", job_id=job.id)


def _log_scan_completed(job: Job) -> None:
    log_event(logger, logging.INFO, "scan_completed", "Computer has delivered everything", job_id=job.id)


async def _job_candidates(db: AsyncSession, job_id: int) -> list[JobCandidate]:
    query = (
        select(JobCandidate)
        .where(JobCandidate.job_id == job_id)
        .order_by(JobCandidate.id.asc())
        .execution_options(populate_existing=True)
    )
    return list((await db.execute(query)).scalars().all())


async def _receive_file(request: Request, max_bytes: int, suffix: str) -> tuple[Path, int, dict]:
    """Stream the multipart field 'file' to a temporary file. Also returns the other fields.

    Call with no transaction open: this can take minutes.
    """
    cfg = request.app.state.settings
    raw_length = request.headers.get("content-length")
    if raw_length is None:
        raise ProblemError(411, "length_required", "Content-Length header is required")
    too_large = ProblemError(
        413, "payload_too_large", f"Upload exceeds maximum allowed size of {max_bytes} bytes"
    )
    # Refused before anything is written to disk.
    if int(raw_length) > max_bytes + cfg.multipart_overhead_bytes:
        raise too_large

    async with request.form() as form:
        file = form.get("file")
        if file is None or not hasattr(file, "read"):
            raise ProblemError(400, "missing_file", "Multipart field 'file' is required")
        fields = {name: value for name, value in form.items() if name != "file"}
        tmp_path, size_bytes = await stream_upload_to_tmp(cfg.artifact_dir, file, suffix, max_bytes)
    return tmp_path, size_bytes, fields


def _number(fields: dict, name: str, low: float, high: float) -> float:
    try:
        value = float(fields[name])
    except (KeyError, TypeError, ValueError):
        value = math.nan
    if not (math.isfinite(value) and low <= value <= high):
        raise ProblemError(422, "invalid_accuracy", f"{name} must be a number from {low:g} to {high:g}")
    return value


@router.put("/{job_id}/inputs")
async def put_inputs(job_id: int, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    """The test images the Pi runs. Fixed once a model has arrived."""
    job = await _resolve_scan_job(request, db, job_id)
    fixed = await _has_model(db, job.id)
    await db.commit()  # no lock and no connection held while the file arrives
    if fixed:
        return {"stored": False}

    cfg = request.app.state.settings
    tmp_path, _, _ = await _receive_file(request, cfg.max_inputs_upload_bytes, ".npy")
    try:
        job = await _resolve_scan_job(request, db, job_id)  # cancelled meanwhile?
        stored = not await _has_model(db, job.id)
        await db.commit()  # nor while it is stored
        if stored:
            # One fixed key per job, so a refusal below must not delete it: what is
            # stored may be another request's. Cleanup removes it when the job ends.
            await request.app.state.storage.save(tmp_path, inputs_key(job))
            await _resolve_scan_job(request, db, job_id, lock=True)
            stored = not await _has_model(db, job_id)
            await db.commit()
    finally:
        safe_unlink(tmp_path)
    return {"stored": stored}


async def _has_model(db: AsyncSession, job_id: int) -> bool:
    return any(c.artifact_path is not None for c in await _job_candidates(db, job_id))


async def _drop_unused(storage: Storage, key: str) -> None:
    try:
        await storage.delete([key])
    except StorageUnavailable:
        pass  # logged by the storage; a leftover is harmless, cleanup removes it


def _is_open(candidate: JobCandidate) -> bool:
    """Still waiting for the computer: no file and no result."""
    return candidate.status == "pending" and candidate.artifact_path is None


@router.put("/{job_id}/candidates/{recipe}")
async def put_candidate(
    job_id: int,
    recipe: Literal[tuple(MENU)],
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """A built model with its accuracy. Sending it again changes nothing."""
    storage = request.app.state.storage
    job = await _resolve_scan_job(request, db, job_id)
    open_now = any(c.recipe == recipe and _is_open(c) for c in await _job_candidates(db, job.id))
    await db.commit()  # no lock and no connection held for the storage, or while the file arrives
    if not await storage.exists(inputs_key(job)):
        raise ProblemError(409, "inputs_missing", "Upload the test images first")
    if not open_now:
        return {"stored": False}

    cfg = request.app.state.settings
    tmp_path, size_bytes, fields = await _receive_file(request, cfg.max_model_upload_bytes, ".onnx")
    try:
        accuracy = _number(fields, "accuracy", 0, 1)
        top5 = _number(fields, "accuracy_top5", 0, 1) if "accuracy_top5" in fields else None
        drop = _number(fields, "accuracy_drop", -1, 1)

        # Stored before the job is locked: a large file must not hold a transaction open.
        key = model_key(job, recipe)
        await storage.save(tmp_path, key)
        may_be_referenced = False  # by the database
        try:
            job = await _resolve_scan_job(request, db, job_id, lock=True)  # cancelled meanwhile?
            candidates = await _job_candidates(db, job.id)
            cand = next((c for c in candidates if c.recipe == recipe), None)
            if cand is None or not _is_open(cand):
                await db.commit()
                return {"stored": False}
            cand.artifact_path = key
            cand.accuracy, cand.accuracy_top5, cand.accuracy_drop = accuracy, top5, drop
            first = _mark_running(job)
            completed = is_scan_complete(candidates)
            await db.flush()  # a refusal of the row itself shows here, before the commit
            # A commit that raises may still have happened. Cleanup removes a real leftover.
            may_be_referenced = True
            await db.commit()
        finally:
            if not may_be_referenced:
                await db.rollback()  # let go of the lock before going to the storage
                await _drop_unused(storage, key)
    finally:
        safe_unlink(tmp_path)

    if first:
        _log_started(job)
    log_event(
        logger,
        logging.INFO,
        "candidate_uploaded",
        f"Computer uploaded {recipe}",
        job_id=job.id,
        recipe=recipe,
        size_bytes=size_bytes,
    )
    if completed:
        _log_scan_completed(job)
    return {"stored": True}


@router.post("/{job_id}/candidates/{recipe}/outcome")
async def report_outcome(
    job_id: int,
    recipe: Literal[tuple(MENU)],
    body: OutcomeRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """A candidate the computer will never send a file for."""
    job = await _resolve_scan_job(request, db, job_id, lock=True)
    candidates = await _job_candidates(db, job.id)
    cand = next((c for c in candidates if c.recipe == recipe), None)
    if cand is None or not _is_open(cand):
        await db.commit()
        return {"stored": False}

    cand.status = body.status
    if body.status == "skipped":
        cand.skip_reason = body.reason[:500]
    else:
        cand.failure_reason = body.reason[:500]
    cand.finished_at = datetime.now(UTC)
    first = _mark_running(job)
    completed = is_scan_complete(candidates)
    _, candidates, finished = await finalize_if_done(db, job.id)  # may be the last open result
    await db.commit()

    if first:
        _log_started(job)
    if completed:
        _log_scan_completed(job)
    if finished:
        await job_ended(request.app.state.storage, job, candidates)
    return {"stored": True}


@router.post("/{job_id}/fail")
async def fail_job(
    job_id: int,
    body: FailRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """The computer cannot go on, for example because of a corrupt calibration image."""
    job = await _resolve_scan_job(request, db, job_id, lock=True)
    mark_failed(job, body.reason)
    candidates = await _job_candidates(db, job.id)
    await db.commit()
    await job_ended(request.app.state.storage, job, candidates)
    return {"id": job.id, "status": job.status}


@router.post("/{job_id}/progress")
async def report_progress(
    job_id: int,
    body: ProgressRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Also the computer's check-in: it repeats the current step every minute."""
    job = await _resolve_scan_job(request, db, job_id, lock=True)
    first = _mark_running(job)
    number, label = _STEPS[body.step]
    if body.step == "building" and body.recipe is not None:
        number += PREFERENCE_ORDER.index(body.recipe)
        label = f"building and measuring {body.recipe}"
    job.progress_current = max(job.progress_current, number)
    job.progress_label = label
    await db.commit()
    if first:
        _log_started(job)
    return {"id": job.id, "status": job.status}
