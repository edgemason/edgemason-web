"""What is deleted from the server, and when (spec P10 §5.6).

Every measured model is kept for good. Only files the user cannot reach are deleted.
"""

import asyncio
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
import logging
from pathlib import Path
import re
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.jobs.job_events import log_job_finished
from app.jobs.state import ACTIVE_JOB_STATUSES, mark_failed
from app.logs import log_event
from app.models import Job, JobCandidate
from app.storage import LocalStorage, inputs_key, job_prefix, sweep_stale_tmp

logger = logging.getLogger(__name__)

_JOB_SEGMENT = re.compile(r"([1-9][0-9]*)-(?:0|[1-9][0-9]*)")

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


async def _delete_inputs(storage: LocalStorage, job: Job) -> None:
    """The test images are only needed while the job runs."""
    key = inputs_key(job)
    if await storage.exists(key):
        await storage.delete([key])
        _log_deleted(job.id, "job_ended")


async def job_ended(storage: LocalStorage, job: Job, candidates: Iterable[JobCandidate]) -> None:
    """Call once, after the commit that ends a job."""
    log_job_finished(job, candidates)
    try:
        await _delete_inputs(storage, job)
    except Exception:  # the answer to the request still stands; the hourly cleanup tries again
        _log_failed("Could not delete the test images", job.id)


async def _delete_unmeasured(
    session_maker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    job_id: int,
    keys: list[str],
) -> None:
    """Of a finished job's files, leave only the models of completed candidates."""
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
            elif cand.artifact_path:
                keep.add(cand.artifact_path)
        # Committed first: a crash from here on leaves a stray file, never a path to nothing.
        await db.commit()

    leftovers = [key for key in keys if key not in keep]
    if leftovers:
        await storage.delete(leftovers)
        _log_deleted(job_id, "unmeasured")


async def _tidy_job_files(
    session_maker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    job_id: int,
    segment: str,
    keys: list[str],
) -> None:
    """`keys` are the files whose first segment is `segment`, of the job `job_id`."""
    async with session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one_or_none()
    # Perhaps the server points at the wrong database, or shares its storage with
    # another one: deleting here could lose everything.
    if job is None:
        _log_failed("Left files alone: their job is not in the database", job_id)
        return
    if job_prefix(job.id, job.created_at) != f"{segment}/":
        _log_failed("Left files alone: their job was created at another time", job_id)
        return
    if job.status in ACTIVE_JOB_STATUSES:
        return
    await _delete_inputs(storage, job)
    if job.finished_at is not None and job.finished_at <= datetime.now(UTC) - UNMEASURED_KEPT_FOR:
        remaining = [key for key in keys if key != inputs_key(job)]
        await _delete_unmeasured(session_maker, storage, job_id, remaining)


def _by_job_segment(keys: Iterable[str]) -> dict[tuple[int, str], list[str]]:
    """The keys laid out as this server writes them, by job. Any other key is not ours to touch."""
    jobs: dict[tuple[int, str], list[str]] = {}
    for key in keys:
        segment, slash, _ = key.partition("/")
        match = _JOB_SEGMENT.fullmatch(segment)
        if slash and match:
            jobs.setdefault((int(match[1]), segment), []).append(key)
    return jobs


async def _close_abandoned(
    session_maker: async_sessionmaker[AsyncSession], storage: LocalStorage, job_id: int, days: int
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
    await job_ended(storage, job, candidates)


async def run_cleanup(
    session_maker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    artifact_dir: Path,
    *,
    unfinished_job_days: int = Settings.unfinished_job_days,
    tmp_max_age_hours: int = Settings.unused_upload_ttl_hours,
) -> None:
    """One pass: close abandoned tests, then tidy the files of finished ones.

    Works from the list of stored keys, so an interrupted pass repairs itself.
    `artifact_dir` holds the temporary uploads, which are on local disk whatever the storage.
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
            await _close_abandoned(session_maker, storage, job_id, unfinished_job_days)
        except Exception:
            _log_failed("Could not close an unfinished job", job_id)

    try:
        stored = _by_job_segment(await storage.list_keys())
    except Exception:
        _log_failed("Could not list the stored files")
        stored = {}
    for (job_id, segment), keys in sorted(stored.items()):
        try:
            await _tidy_job_files(session_maker, storage, job_id, segment, keys)
        except Exception:
            _log_failed("Could not tidy a job's files", job_id)

    sweep_stale_tmp(artifact_dir, max_age_hours=tmp_max_age_hours)


async def run_cleanup_loop(
    session_maker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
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
                storage,
                artifact_dir,
                unfinished_job_days=unfinished_job_days,
                tmp_max_age_hours=tmp_max_age_hours,
            )
        except Exception:
            _log_failed("Cleanup pass failed")
        await asyncio.sleep(CLEANUP_EVERY_S)
