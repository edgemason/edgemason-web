"""What is deleted from the server, and when (spec P10 §5.6).

Every measured model is kept for good. Only files the user cannot reach are deleted.
"""

import asyncio
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
import logging
from pathlib import Path
import shutil
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.jobs.job_events import log_job_finished
from app.jobs.state import ACTIVE_JOB_STATUSES, mark_failed
from app.logs import log_event
from app.models import Job, JobCandidate
from app.storage import sweep_stale_tmp

logger = logging.getLogger(__name__)

# A measurement the Pi is still finishing after a cancel needs its model a little longer.
UNMEASURED_KEPT_FOR = timedelta(days=1)
CLEANUP_EVERY_S = 3600


def _log_deleted(job_id: int, reason: str) -> None:
    log_event(logger, logging.INFO, "job_files_deleted", "Deleted job files", job_id=job_id, reason=reason)


def _log_failed(message: str, job_id: int | None = None) -> None:
    """For something cleanup could not do or will not touch; keeps the exception, if any."""
    logger.warning(
        message,
        exc_info=sys.exc_info()[0] is not None,
        extra={"event": "cleanup_failed", "fields": {"job_id": job_id}},
    )


def _delete_inputs(artifact_dir: Path, job_id: int) -> None:
    """The test images are only needed while the job runs."""
    path = artifact_dir / str(job_id) / "inputs.npy"
    if path.exists():
        path.unlink(missing_ok=True)
        _log_deleted(job_id, "job_ended")


def job_ended(artifact_dir: Path, job: Job, candidates: Iterable[JobCandidate]) -> None:
    """Call once, after the commit that ends a job."""
    log_job_finished(job, candidates)
    try:
        _delete_inputs(artifact_dir, job.id)
    except OSError:  # the answer to the request still stands; the hourly cleanup tries again
        _log_failed("Could not delete the test images", job.id)


async def _delete_unmeasured(
    session_maker: async_sessionmaker[AsyncSession], job_dir: Path, job_id: int
) -> None:
    """Leave only the models of completed candidates in a finished job's folder."""
    async with session_maker() as db:
        # Job row first, as everywhere: a measurement cannot complete a candidate meanwhile.
        await db.execute(select(Job.id).where(Job.id == job_id).with_for_update())
        candidates = (
            await db.execute(select(JobCandidate).where(JobCandidate.job_id == job_id))
        ).scalars().all()
        keep: set[str] = set()
        for cand in candidates:
            if cand.status != "completed":
                cand.artifact_path = None
                continue
            # By name, not full path: ARTIFACT_DIR may have moved since the path was stored.
            keep.add(f"{cand.recipe}.onnx")
            if cand.artifact_path:
                keep.add(Path(cand.artifact_path).name)
        # Committed first: a crash from here on leaves a stray file, never a path to nothing.
        await db.commit()

    leftovers = [entry for entry in job_dir.iterdir() if entry.name not in keep]
    for entry in leftovers:
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    if leftovers:
        _log_deleted(job_id, "unmeasured")


async def _tidy_job_folder(
    session_maker: async_sessionmaker[AsyncSession], artifact_dir: Path, job_id: int
) -> None:
    async with session_maker() as db:
        row = (await db.execute(select(Job.status, Job.finished_at).where(Job.id == job_id))).first()
    if row is None:
        # Perhaps the server points at the wrong database: deleting here could lose everything.
        _log_failed("Left a folder alone: its job is not in the database", job_id)
        return
    status, finished_at = row
    if status in ACTIVE_JOB_STATUSES:
        return
    _delete_inputs(artifact_dir, job_id)
    if finished_at is not None and finished_at <= datetime.now(UTC) - UNMEASURED_KEPT_FOR:
        await _delete_unmeasured(session_maker, artifact_dir / str(job_id), job_id)


def _job_folder_ids(artifact_dir: Path) -> list[int]:
    return sorted(
        int(entry.name)
        for entry in artifact_dir.iterdir()
        if entry.name.isdecimal() and entry.name == str(int(entry.name)) and entry.is_dir()
    )


async def _close_abandoned(
    session_maker: async_sessionmaker[AsyncSession], artifact_dir: Path, job_id: int, days: int
) -> None:
    async with session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id).with_for_update())).scalar_one()
        if job.status not in ACTIVE_JOB_STATUSES:  # finished since it was listed
            return
        mark_failed(job, f"This test wasn't finished within {days} days.")
        candidates = (
            await db.execute(select(JobCandidate).where(JobCandidate.job_id == job_id))
        ).scalars().all()
        await db.commit()
    job_ended(artifact_dir, job, candidates)


async def run_cleanup(
    session_maker: async_sessionmaker[AsyncSession],
    artifact_dir: Path,
    *,
    unfinished_job_days: int = Settings.unfinished_job_days,
    tmp_max_age_hours: int = Settings.unused_upload_ttl_hours,
) -> None:
    """One pass: close abandoned tests, then tidy the folders of finished ones.

    Works from the folders on disk, so an interrupted pass repairs itself.
    """
    cutoff = datetime.now(UTC) - timedelta(days=unfinished_job_days)
    async with session_maker() as db:
        abandoned = (
            await db.execute(
                select(Job.id).where(Job.status.in_(ACTIVE_JOB_STATUSES), Job.created_at <= cutoff)
            )
        ).scalars().all()
    for job_id in abandoned:
        try:
            await _close_abandoned(session_maker, artifact_dir, job_id, unfinished_job_days)
        except Exception:
            _log_failed("Could not close an unfinished job", job_id)

    for job_id in _job_folder_ids(artifact_dir):
        try:
            await _tidy_job_folder(session_maker, artifact_dir, job_id)
        except Exception:
            _log_failed("Could not tidy a job folder", job_id)

    sweep_stale_tmp(artifact_dir, max_age_hours=tmp_max_age_hours)


async def run_cleanup_loop(
    session_maker: async_sessionmaker[AsyncSession],
    artifact_dir: Path,
    *,
    unfinished_job_days: int = Settings.unfinished_job_days,
    tmp_max_age_hours: int = Settings.unused_upload_ttl_hours,
) -> None:
    """The server's background task: a pass at startup, then one every hour."""
    while True:
        try:
            await run_cleanup(
                session_maker,
                artifact_dir,
                unfinished_job_days=unfinished_job_days,
                tmp_max_age_hours=tmp_max_age_hours,
            )
        except Exception:
            _log_failed("Cleanup pass failed")
        await asyncio.sleep(CLEANUP_EVERY_S)
