"""What is deleted from the server, and when (spec P10 §5.6).

Every measured model is kept for good. Only files the user cannot reach are deleted.
"""

from collections.abc import Iterable
import logging
from pathlib import Path

from app.logs import log_event
from app.models import Job, JobCandidate
from app.optimizer.job_events import log_job_finished

logger = logging.getLogger(__name__)


def _log_deleted(job_id: int, reason: str) -> None:
    log_event(logger, logging.INFO, "job_files_deleted", "Deleted job files", job_id=job_id, reason=reason)


def _log_failed(message: str, job_id: int | None = None) -> None:
    """Call from an except block, or for something cleanup will not touch."""
    log_event(logger, logging.WARNING, "cleanup_failed", message, job_id=job_id)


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
