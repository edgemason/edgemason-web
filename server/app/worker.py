import asyncio
from datetime import UTC, datetime
import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.logs import log_event
from app.models import Job, JobCandidate
from app.optimizer.job_events import log_job_finished
from app.optimizer.runner import _cleanup_job_dataset, run_job
from app.storage import ensure_artifact_dirs, sweep_stale_tmp

logger = logging.getLogger(__name__)

MAX_JOB_RESTARTS = 2  # bound server-restart loops on broken or oversized models
_RESTART_LIMIT_REASON = (
    "The server stopped several times while preparing this model, "
    "so this test was ended. The model may be too large."
)


async def recover_interrupted_jobs(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with session_maker() as db:
        running_ids = list(
            (
                await db.execute(
                    select(Job.id)
                    .where(Job.status == "running", Job.dataset_path.is_not(None))
                    .order_by(Job.id.asc())
                )
            )
            .scalars()
            .all()
        )
        final_ids = list(
            (
                await db.execute(
                    select(Job.id)
                    .where(
                        Job.status.in_(("succeeded", "no_fit", "failed", "cancelled")),
                        Job.dataset_path.is_not(None),
                    )
                    .order_by(Job.id.asc())
                )
            )
            .scalars()
            .all()
        )

    for jid in running_ids:
        restarted_log: tuple[int, int, int] | None = None
        failed_log: tuple[Job, list[JobCandidate]] | None = None
        async with session_maker() as db:
            job = (
                await db.execute(select(Job).where(Job.id == jid).with_for_update())
            ).scalar_one_or_none()
            if job is None or job.status != "running" or job.dataset_path is None:
                continue

            if job.restart_count < MAX_JOB_RESTARTS:
                job.status = "pending"
                job.restart_count += 1
                job.progress_label = "restarting after a server interruption"
                half_built = (
                    await db.execute(
                        select(JobCandidate)
                        .where(
                            JobCandidate.job_id == job.id,
                            JobCandidate.status == "running",
                            JobCandidate.artifact_path.is_(None),
                        )
                        .with_for_update()
                    )
                ).scalars().all()
                for cand in half_built:
                    cand.status = "pending"
                restarted_log = (job.id, job.owner_id, job.restart_count)
                await db.commit()
            else:
                job.status = "failed"
                job.finished_at = datetime.now(UTC)
                job.progress_label = "failed"
                job.failure_reason = _RESTART_LIMIT_REASON
                cands = list(
                    (
                        await db.execute(
                            select(JobCandidate).where(JobCandidate.job_id == job.id)
                        )
                    )
                    .scalars()
                    .all()
                )
                failed_log = (job, cands)
                await db.commit()

        if restarted_log is not None:
            r_jid, r_uid, r_count = restarted_log
            log_event(
                logger,
                logging.WARNING,
                "job_restarted",
                f"Restarting interrupted job {r_jid} (restart_count={r_count})",
                job_id=r_jid,
                user_id=r_uid,
                restart_count=r_count,
            )
        elif failed_log is not None:
            f_job, f_cands = failed_log
            log_job_finished(f_job, f_cands)
            await _cleanup_job_dataset(session_maker, f_job.id)

    for jid in final_ids:
        await _cleanup_job_dataset(session_maker, jid)


@retry(
    retry=retry_if_exception_type(SQLAlchemyError),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=0.2, min=0.2, max=2.0),
    reraise=True,
)
async def _fetch_next_pending_job_id(session_maker: async_sessionmaker[AsyncSession]) -> int | None:
    async with session_maker() as db:
        stmt = (
            select(Job.id)
            .where(Job.status == "pending")
            .order_by(Job.created_at.asc(), Job.id.asc())
            .limit(1)
        )
        return (await db.execute(stmt)).scalar_one_or_none()


async def run_worker_loop(
    session_maker: async_sessionmaker[AsyncSession],
    artifact_dir: Path,
    wakeup_event: asyncio.Event,
    unused_upload_ttl_hours: int = 24,
) -> None:
    ensure_artifact_dirs(artifact_dir)
    sweep_stale_tmp(artifact_dir, max_age_hours=unused_upload_ttl_hours)

    recovery_needed = True
    while True:
        try:
            if recovery_needed:
                await recover_interrupted_jobs(session_maker)
                recovery_needed = False
            job_id = await _fetch_next_pending_job_id(session_maker)
            if job_id is not None:
                await run_job(job_id, session_maker, artifact_dir)
                continue
        except asyncio.CancelledError:
            raise
        except Exception:
            recovery_needed = True
            logger.exception("Unexpected error in optimizer worker loop", extra={"event": "worker_crash"})

        wakeup_event.clear()
        try:
            await asyncio.wait_for(wakeup_event.wait(), timeout=0.5)  # fast fallback poll if wakeup is missed
        except TimeoutError:
            pass
