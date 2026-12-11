from datetime import UTC, datetime

from app.models import Job, JobCandidate

PREFERENCE_ORDER = ["fp32", "int8_k1", "int8_k2", "int8_k4", "int8_full"]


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
