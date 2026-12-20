from pathlib import Path
import secrets
import shutil
import time

from fastapi import UploadFile
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.errors import ProblemError

CHUNK_SIZE = 1024 * 1024  # 1 MiB streaming buffer for bounded memory during uploads


def ensure_artifact_dirs(artifact_dir: Path) -> None:
    artifact_dir.mkdir(parents=True, exist_ok=True)
    (artifact_dir / "tmp").mkdir(parents=True, exist_ok=True)


def sweep_stale_tmp(artifact_dir: Path, max_age_hours: int = 24) -> int:
    tmp_dir = artifact_dir / "tmp"
    if not tmp_dir.exists():
        return 0
    cutoff = time.time() - max_age_hours * 3600
    removed = 0
    for entry in tmp_dir.iterdir():
        try:
            if entry.is_file() and entry.stat().st_mtime < cutoff:
                entry.unlink(missing_ok=True)
                removed += 1
        except OSError:
            pass
    return removed


async def stream_upload_to_tmp(
    artifact_dir: Path,
    upload_file: UploadFile,
    suffix: str,
    max_bytes: int,
) -> tuple[Path, int]:
    ensure_artifact_dirs(artifact_dir)
    dest = artifact_dir / "tmp" / f"{secrets.token_hex(16)}{suffix}"
    total = 0
    try:
        with dest.open("wb") as out:
            while True:
                chunk = await upload_file.read(CHUNK_SIZE)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ProblemError(
                        413,
                        "payload_too_large",
                        f"Uploaded file exceeds maximum allowed size of {max_bytes} bytes.",
                    )
                out.write(chunk)
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    return dest, total


@retry(
    retry=retry_if_exception_type(OSError),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=0.2, min=0.2, max=1.0),
    reraise=True,
)
def move_to_job_dir(artifact_dir: Path, job_id: int, src_path: Path, dest_name: str) -> Path:
    job_dir = artifact_dir / str(job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    dest = job_dir / dest_name
    shutil.move(str(src_path), str(dest))
    return dest


def job_artifact_path(artifact_dir: Path, job_id: int, filename: str) -> Path:
    return artifact_dir / str(job_id) / filename


def safe_unlink(path: Path | str | None) -> None:
    if path is None:
        return
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass
