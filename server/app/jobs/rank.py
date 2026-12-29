from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Job, JobCandidate

# Every candidate a job has, as listed to the user. Must match the pipeline's list.
MENU = ["fp32", "int8_full", "int8_k1", "int8_k2", "int8_k4"]
# The order they are built in, and the order of preference for the winner.
PREFERENCE_ORDER = ["fp32", "int8_k1", "int8_k2", "int8_k4", "int8_full"]

# Progress steps before the first candidate: dataset check, baseline, layer scan.
PROGRESS_STAGES_BEFORE_CANDIDATES = 3


def _meets_all(job: Job, c: JobCandidate) -> bool:
    return (
        c.status == "completed"
        and c.latency_p50_ms is not None
        and c.memory_peak_mb is not None
        and c.accuracy_drop is not None
        and c.latency_p50_ms <= job.limit_latency_ms
        and c.memory_peak_mb <= job.limit_memory_mb
        and c.accuracy_drop <= job.limit_accuracy_drop
    )


def _tightest_limit_label(job: Job, completed: list[JobCandidate]) -> str:
    failed_latency = sum(
        1 for c in completed if c.latency_p50_ms is not None and c.latency_p50_ms > job.limit_latency_ms
    )
    failed_memory = sum(
        1 for c in completed if c.memory_peak_mb is not None and c.memory_peak_mb > job.limit_memory_mb
    )
    failed_acc = sum(
        1 for c in completed if c.accuracy_drop is not None and c.accuracy_drop > job.limit_accuracy_drop
    )
    counts = [
        (failed_latency, f"limit_latency_ms ({job.limit_latency_ms} ms)"),
        (failed_memory, f"limit_memory_mb ({job.limit_memory_mb} MB)"),
        (failed_acc, f"limit_accuracy_drop ({job.limit_accuracy_drop:.4f})"),
    ]
    counts.sort(key=lambda x: -x[0])
    if counts[0][0] > 0:
        return f"no candidate met {counts[0][1]}"
    return "no candidate met all limits"


def select_winner(job: Job, candidates: list[JobCandidate]) -> JobCandidate | None:
    winner = next(
        (
            c
            for recipe in PREFERENCE_ORDER
            for c in candidates
            if c.recipe == recipe and _meets_all(job, c)
        ),
        None,
    )
    now = datetime.now(UTC)
    if winner is not None:
        job.status = "succeeded"
        job.winner_candidate_id = winner.id
        job.winner_recipe = winner.recipe
        job.progress_label = f"completed (winner: {winner.recipe})"
        job.progress_current = job.progress_total
        job.finished_at = now
        return winner

    completed = [c for c in candidates if c.status == "completed"]
    job.winner_candidate_id = None
    job.winner_recipe = None
    job.finished_at = now
    job.progress_current = job.progress_total
    if completed:
        job.status = "no_fit"
        job.progress_label = _tightest_limit_label(job, completed)
    else:
        job.status = "failed"
        job.failure_reason = "all_candidates_failed"
        job.progress_label = "failed"
    return None


async def finalize_if_done(
    db: AsyncSession, job_id: int
) -> tuple[Job | None, list[JobCandidate], bool]:
    """Close the job if no candidate is still open. The one place that decides this.

    Locks the job row and re-reads everything, so two results arriving at once cannot
    both see the other one as open. Lock order everywhere: job row, then candidate rows.
    Call before commit; after the commit, log job_finished if the third value is True.
    """
    await db.flush()
    job = (
        await db.execute(
            select(Job).where(Job.id == job_id).with_for_update().execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    cands = list(
        (
            await db.execute(
                select(JobCandidate)
                .where(JobCandidate.job_id == job_id)
                .order_by(JobCandidate.id.asc())
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    if job is None or job.status != "running":
        return job, cands, False
    if any(c.status in ("pending", "running") for c in cands):
        return job, cands, False
    select_winner(job, cands)
    return job, cands, True
