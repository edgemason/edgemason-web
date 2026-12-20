import asyncio
import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.models import Job
from app.optimizer.runner import run_job
from app.storage import ensure_artifact_dirs, sweep_stale_tmp

logger = logging.getLogger(__name__)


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

    while True:
        try:
            job_id = await _fetch_next_pending_job_id(session_maker)
            if job_id is not None:
                await run_job(job_id, session_maker, artifact_dir)
                continue
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Unexpected error in optimizer worker loop", extra={"event": "worker_crash"})

        wakeup_event.clear()
        try:
            await asyncio.wait_for(wakeup_event.wait(), timeout=0.5)  # fast fallback poll if wakeup is missed
        except TimeoutError:
            pass
