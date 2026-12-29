"""Rules about where a job is, shared by the routes and the cleanup."""

from datetime import UTC, datetime

from app.models import Job, JobCandidate

ACTIVE_JOB_STATUSES = ("pending", "running")


def is_scan_complete(candidates: list[JobCandidate]) -> bool:
    """True once the computer has nothing left to send: every candidate has a file or a result."""
    return all(
        c.artifact_path is not None or c.status in ("completed", "failed", "skipped") for c in candidates
    )


def mark_failed(job: Job, reason: str) -> None:
    """End the job as failed. After the commit, call cleanup.job_ended."""
    job.status = "failed"
    job.failure_reason = reason
    job.progress_label = "failed"
    job.finished_at = datetime.now(UTC)
