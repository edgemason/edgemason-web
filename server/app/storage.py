"""Where job files live, and the temporary files of uploads (spec P11 §5.1, §5.2)."""

import asyncio
from datetime import UTC, datetime, timedelta
import logging
import os
from pathlib import Path
import secrets
import shutil
import time

from fastapi import Response, UploadFile
from fastapi.responses import FileResponse
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.errors import ProblemError
from app.models import Job

CHUNK_SIZE = 1024 * 1024  # 1 MiB streaming buffer for bounded memory during uploads

logger = logging.getLogger(__name__)


class StorageUnavailable(ProblemError):
    """A job file could not be read, written or deleted. The client may try again."""

    def __init__(self) -> None:
        super().__init__(
            503, "storage_unavailable", "The file storage is not available; try again shortly"
        )


def job_prefix(job_id: int, created_at: datetime) -> str:
    """The first part of every key of a job.

    The creation time keeps databases that share a bucket from touching each other's files.
    """
    created_us = (created_at - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)
    return f"{job_id}-{created_us}/"


def inputs_key(job: Job) -> str:
    return job_prefix(job.id, job.created_at) + "inputs.npy"


def model_key(job: Job, recipe: str) -> str:
    """A new key every time, so a model the Pi may already have is never replaced."""
    return job_prefix(job.id, job.created_at) + f"{recipe}-{secrets.token_hex(4)}.onnx"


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


def safe_unlink(path: Path | str | None) -> None:
    if path is None:
        return
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


@retry(
    retry=retry_if_exception_type(OSError),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=0.2, min=0.2, max=1.0),
    reraise=True,
)
def _move(src_path: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src_path), str(dest))


class LocalStorage:
    """Job files on this machine's disk: a key is a path under the artifact folder.

    Rows from before keys hold an absolute path, which works here unchanged.
    """

    def __init__(self, root: Path) -> None:
        self.root = root

    async def save(self, src_path: Path, key: str) -> None:
        """Store the file under the key. The source file may be consumed."""
        await self._run(_move, src_path, self.root / key)

    async def exists(self, key: str) -> bool:
        return await self._run((self.root / key).is_file)

    async def list_keys(self, prefix: str = "") -> list[str]:
        return await self._run(self._list, prefix)

    async def delete(self, keys: list[str]) -> None:
        """A key that is not there is no error."""
        await self._run(self._delete, keys)

    def download_response(self, key: str, filename: str) -> Response:
        return FileResponse(
            path=self.root / key, media_type="application/octet-stream", filename=filename
        )

    async def _run(self, operation, *args):
        try:
            return await asyncio.to_thread(operation, *args)
        except OSError as exc:
            logger.warning(
                "File storage failed", exc_info=True, extra={"event": "storage_failed"}
            )
            raise StorageUnavailable() from exc

    def _list(self, prefix: str) -> list[str]:
        keys = []
        for folder, _, names in os.walk(self.root):
            for name in names:
                key = (Path(folder) / name).relative_to(self.root).as_posix()
                if key.startswith(prefix):
                    keys.append(key)
        return sorted(keys)

    def _delete(self, keys: list[str]) -> None:
        for key in keys:
            path = self.root / key
            path.unlink(missing_ok=True)
            # A bucket has no folders, so none is left behind here either.
            for folder in path.parents:
                if folder == self.root:
                    break
                try:
                    folder.rmdir()
                except OSError:  # not empty
                    break
