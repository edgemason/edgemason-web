from __future__ import annotations

from collections.abc import Iterable
import logging

from app.logs import log_event
from app.models import Job, JobCandidate

logger = logging.getLogger(__name__)

_CANDIDATE_STATUSES = ("completed", "failed", "skipped", "pending", "running")


def log_job_finished(job: Job, candidates: Iterable[JobCandidate]) -> None:
    counts = dict.fromkeys(_CANDIDATE_STATUSES, 0)
    for cand in candidates:
        if cand.status in counts:
            counts[cand.status] += 1

    duration_s: float | None = None
    if job.finished_at is not None and job.created_at is not None:
        duration_s = round(max(0.0, (job.finished_at - job.created_at).total_seconds()), 1)

    fields: dict[str, object] = {
        "job_id": job.id,
        "user_id": job.owner_id,
        "device_id": job.device_id,
        "status": job.status,
        "failure_reason": job.failure_reason[:500] if job.failure_reason else None,
        "winner_recipe": job.winner_recipe,
        "duration_s": duration_s,
        "candidates": counts,
    }
    started_at = getattr(job, "started_at", None)
    if started_at is not None and job.finished_at is not None:
        fields["run_s"] = round(max(0.0, (job.finished_at - started_at).total_seconds()), 1)

    level = logging.WARNING if job.status == "failed" else logging.INFO
    log_event(
        logger,
        level,
        "job_finished",
        f"Job {job.id} finished with status={job.status}",
        **fields,
    )
