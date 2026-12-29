"""Try the bucket the server is set to use, by hand (spec P11 §6).

    cd server && uv run python -m app.check_storage

Uploads, downloads by a signed link, lists and deletes one object under `check/`. The object is
large enough to be uploaded in parts, as a model is. It reads the
server's settings, whatever STORAGE_BACKEND says, and needs no database. Nothing it prints
holds a key or a signed link, so it never prints an error's own message.
"""

import asyncio
from dataclasses import replace
import logging
from pathlib import Path
import secrets
import sys
import tempfile
from urllib.error import HTTPError
from urllib.request import urlopen

from boto3.s3.transfer import TransferConfig

from app.config import get_settings
from app.storage import S3Storage

PREFIX = "check/"  # the server's cleanup touches no key under it
# From this size on, boto3 uploads in parts.
OBJECT_BYTES = TransferConfig().multipart_threshold
TIMEOUT_S = 60


class CheckFailed(Exception):
    """The bucket answered, but not as the server needs. The message is ours, so it is printed."""


def _reason(error: BaseException) -> str:
    """What went wrong, without the error's message: that can quote a link or a key."""
    innermost = error
    while error is not None:
        if isinstance(error, CheckFailed):
            return str(error)
        if isinstance(error, HTTPError):
            return f"HTTP {error.code}"
        answer = getattr(error, "response", None)
        if isinstance(answer, dict):  # the bucket's own error code
            return str(answer.get("Error", {}).get("Code"))
        innermost, error = error, error.__cause__ or error.__context__
    return type(innermost).__name__


def _download(url: str, filename: str, content: bytes) -> None:
    with urlopen(url, timeout=TIMEOUT_S) as answer:
        if answer.read() != content:
            raise CheckFailed("the file came back changed")
        if filename not in answer.headers.get("Content-Disposition", ""):
            raise CheckFailed("the link did not set the file name")


async def _check(storage: S3Storage) -> bool:
    filename = f"{secrets.token_hex(8)}.txt"
    key = PREFIX + filename
    content = secrets.token_bytes(OBJECT_BYTES)

    async def upload() -> None:
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / filename
            source.write_bytes(content)
            await storage.save(source, key)

    async def download() -> None:
        link = storage.download_response(key, filename).headers["location"]
        await asyncio.to_thread(_download, link, filename, content)

    async def find_in_list() -> None:
        if key not in await storage.list_keys(PREFIX):
            raise CheckFailed("the object is not in the list")

    async def delete() -> None:
        await storage.delete([key])
        if await storage.exists(key):
            raise CheckFailed("the object is still there")

    upload_succeeded = delete_succeeded = False
    try:
        for name, step in (
            ("upload", upload),
            ("download", download),
            ("list", find_in_list),
            ("delete", delete),
        ):
            try:
                await step()
            except Exception as error:
                print(f"FAILED  {name}: {_reason(error)}")
                return False
            print(f"ok      {name}")
            upload_succeeded = True
            delete_succeeded = name == "delete"
        return True
    finally:
        if upload_succeeded and not delete_succeeded:
            try:
                await storage.delete([key])
            except Exception:
                print(f"The object {key} is still in the bucket; delete it by hand.")


def main() -> int:
    try:
        settings = replace(get_settings(), storage_backend="s3")
    except ValueError as error:  # names the settings, never their values
        print(f"FAILED  settings: {error}")
        return 1
    try:
        storage = S3Storage(settings)
    except Exception as error:
        print(f"FAILED  settings: {_reason(error)} (is EDGEMASON_S3_ENDPOINT_URL an address?)")
        return 1
    print(f"Checking bucket {settings.s3_bucket}")
    return 0 if asyncio.run(_check(storage)) else 1


if __name__ == "__main__":
    # The storage module logs failures with their messages; this prints its own.
    logging.getLogger("app.storage").disabled = True
    sys.exit(main())
