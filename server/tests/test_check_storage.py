"""The storage check the user runs by hand (spec P11 §6), here against the fake bucket only."""

import os
from pathlib import Path
import subprocess
import sys
import uuid

import boto3
import pytest

from tests.conftest import FAKE_S3, REPO_ROOT

SERVER = REPO_ROOT / "server"
# Nothing listens there: the check must not need a database.
NO_DATABASE = "postgresql+asyncpg://nobody:nothing@127.0.0.1:1/nothing"


def _bucket(endpoint: str):
    session = boto3.session.Session(
        aws_access_key_id=FAKE_S3["s3_access_key_id"],
        aws_secret_access_key=FAKE_S3["s3_secret_access_key"],
        region_name=FAKE_S3["s3_region"],
    )
    name = f"check-{uuid.uuid4().hex}"
    bucket = session.resource("s3", endpoint_url=endpoint).Bucket(name)
    bucket.create()
    return bucket


def _environment(endpoint: str, bucket: str) -> dict[str, str]:
    """Every setting is given, so that no .env file can point the check anywhere else."""
    return {
        **os.environ,
        "DATABASE_URL": NO_DATABASE,
        "STORAGE_BACKEND": "local",  # the check looks at the bucket before anyone switches
        "EDGEMASON_S3_ENDPOINT_URL": endpoint,
        "EDGEMASON_S3_BUCKET": bucket,
        **{f"EDGEMASON_{name.upper()}": value for name, value in FAKE_S3.items()},
        "NO_PROXY": "127.0.0.1",
    }


def _check(env: dict[str, str]) -> subprocess.CompletedProcess:
    """The command of the README, with this interpreter."""
    return subprocess.run(
        [sys.executable, "-m", "app.check_storage"],
        cwd=SERVER,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _assert_no_credentials(output: str) -> None:
    for secret in (FAKE_S3["s3_access_key_id"], FAKE_S3["s3_secret_access_key"], "X-Amz"):
        assert secret not in output


def test_a_working_bucket_passes_and_is_left_as_it_was(fake_s3):
    bucket = _bucket(fake_s3)
    bucket.put_object(Key="check/someone-elses", Body=b"stays")

    run = _check(_environment(fake_s3, bucket.name))

    output = run.stdout + run.stderr
    assert run.returncode == 0, output
    for step in ("upload", "download", "list", "delete"):
        assert f"ok      {step}" in run.stdout
    assert [o.key for o in bucket.objects.all()] == ["check/someone-elses"]
    _assert_no_credentials(output)


def test_a_failure_names_the_step_and_the_reason(fake_s3):
    run = _check(_environment(fake_s3, f"no-such-bucket-{uuid.uuid4().hex}"))

    output = run.stdout + run.stderr
    assert run.returncode == 1, output
    assert "FAILED  upload: NoSuchBucket" in run.stdout
    assert "Traceback" not in output
    _assert_no_credentials(output)


def test_a_missing_setting_is_named(fake_s3):
    env = _environment(fake_s3, "any")
    env["EDGEMASON_S3_SECRET_ACCESS_KEY"] = ""

    run = _check(env)

    output = run.stdout + run.stderr
    assert run.returncode == 1, output
    assert "EDGEMASON_S3_SECRET_ACCESS_KEY" in run.stdout
    assert "Traceback" not in output
    _assert_no_credentials(output)


def test_a_failed_download_still_removes_the_object(fake_s3, monkeypatch, capsys):
    from urllib.error import HTTPError

    from app import check_storage

    bucket = _bucket(fake_s3)
    for name, value in _environment(fake_s3, bucket.name).items():
        monkeypatch.setenv(name, value)

    def refused(url, **kwargs):
        raise HTTPError(url, 403, "Forbidden", None, None)

    monkeypatch.setattr(check_storage, "urlopen", refused)

    assert check_storage.main() == 1

    output = "".join(capsys.readouterr())
    assert "FAILED  download: HTTP 403" in output
    assert list(bucket.objects.all()) == []
    _assert_no_credentials(output)


def test_the_object_is_large_enough_to_be_uploaded_in_parts(fake_s3, monkeypatch):
    from app import check_storage
    from app.storage import S3Storage

    bucket = _bucket(fake_s3)
    for name, value in _environment(fake_s3, bucket.name).items():
        monkeypatch.setenv(name, value)
    tags = []
    real_delete = S3Storage.delete

    async def _note_then_delete(storage, keys):
        tags.extend(bucket.Object(key).e_tag for key in keys)
        await real_delete(storage, keys)

    monkeypatch.setattr(S3Storage, "delete", _note_then_delete)

    assert check_storage.main() == 0
    assert tags and all(tag.endswith('-1"') for tag in tags), tags  # one part
