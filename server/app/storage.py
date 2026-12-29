"""Where job files live, and the temporary files of uploads (spec P11 §5.1, §5.2, §5.6)."""

import asyncio
from datetime import UTC, datetime, timedelta
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import time

import boto3
from boto3.exceptions import Boto3Error
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Response, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.config import Settings
from app.errors import ProblemError
from app.models import Job

CHUNK_SIZE = 1024 * 1024  # 1 MiB streaming buffer for bounded memory during uploads
LINK_VALID_S = 3600
BUCKET_PAGE = 1000  # the most keys a bucket lists or deletes in one call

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


_KEY_OF_A_JOB = re.compile(r"(([1-9][0-9]*)-(?:0|[1-9][0-9]*)/).*", re.DOTALL)


def parse_job_key(key: str) -> tuple[int, str] | None:
    """The job ID and `job_prefix` of a key, or None for a key of any other form."""
    match = _KEY_OF_A_JOB.fullmatch(key)
    return (int(match[2]), match[1]) if match else None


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


async def _off_the_event_loop(operation, *args, failures: tuple[type[Exception], ...]):
    """Run a blocking storage operation in a thread. Its failure is the client's 503."""
    try:
        return await asyncio.to_thread(operation, *args)
    except failures as exc:
        logger.warning("File storage failed", exc_info=True, extra={"event": "storage_failed"})
        raise StorageUnavailable() from exc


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
        return await _off_the_event_loop(operation, *args, failures=(OSError,))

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


class S3Storage:
    """Job files in a bucket of an S3-compatible service. Downloads go straight from it."""

    def __init__(self, settings: Settings) -> None:
        self.bucket = settings.s3_bucket
        # Everything is given here, so nothing of the machine's own AWS setup decides
        # where the files go. Making the client contacts nothing.
        self.client = boto3.session.Session().client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            region_name=settings.s3_region,
            aws_access_key_id=settings.s3_access_key_id,
            aws_secret_access_key=settings.s3_secret_access_key,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                # Other services than AWS do not all take the newer checksums.
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
                # The only retries: a busy service answers 503 SlowDown.
                retries={"mode": "standard", "total_max_attempts": 3},
            ),
        )

    async def save(self, src_path: Path, key: str) -> None:
        """Store the file under the key, in parts if it is large."""
        await self._run(self.client.upload_file, str(src_path), self.bucket, key)

    async def exists(self, key: str) -> bool:
        return await self._run(self._exists, key)

    async def list_keys(self, prefix: str = "") -> list[str]:
        return await self._run(self._list, prefix)

    async def delete(self, keys: list[str]) -> None:
        """A key that is not there is no error."""
        await self._run(self._delete, keys)

    def download_response(self, key: str, filename: str) -> Response:
        """A redirect to a signed link, new each time. Signing contacts nothing."""
        url = self.client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ResponseContentDisposition": f'attachment; filename="{filename}"',
                "ResponseContentType": "application/octet-stream",
            },
            ExpiresIn=LINK_VALID_S,
        )
        return RedirectResponse(url, status_code=302)

    async def _run(self, operation, *args):
        return await _off_the_event_loop(
            operation, *args, failures=(BotoCoreError, ClientError, Boto3Error, OSError)
        )

    def _exists(self, key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
                raise
            # A missing bucket answers the same here; listing it raises its own error.
            self.client.list_objects_v2(Bucket=self.bucket, MaxKeys=1)
            return False
        return True

    def _list(self, prefix: str) -> list[str]:
        pages = self.client.get_paginator("list_objects_v2").paginate(
            Bucket=self.bucket, Prefix=prefix
        )
        return [item["Key"] for page in pages for item in page.get("Contents", [])]

    def _delete(self, keys: list[str]) -> None:
        for start in range(0, len(keys), BUCKET_PAGE):
            objects = [{"Key": key} for key in keys[start : start + BUCKET_PAGE]]
            answer = self.client.delete_objects(
                Bucket=self.bucket, Delete={"Objects": objects, "Quiet": True}
            )
            # The call succeeds even when some of the objects are still there.
            if errors := answer.get("Errors"):
                raise ClientError({"Error": errors[0]}, "DeleteObjects")


Storage = LocalStorage | S3Storage


async def download_if_stored(
    storage: Storage, key: str, filename: str, *, missing: ProblemError
) -> Response:
    """The download of a stored file; `missing` is raised if there is none."""
    if not await storage.exists(key):
        raise missing
    return storage.download_response(key, filename)


def make_storage(settings: Settings) -> Storage:
    if settings.storage_backend == "s3":
        return S3Storage(settings)
    return LocalStorage(settings.artifact_dir)
