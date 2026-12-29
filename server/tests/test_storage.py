"""All job files go through one storage interface (spec P11 §5.1-§5.3)."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
import io
import logging
import re
import time
from urllib.parse import parse_qs, urlsplit

from botocore.awsrequest import AWSResponse
from botocore.exceptions import EndpointConnectionError
from httpx import AsyncClient
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import storage as storage_module
from app.logs import setup_logging
from app.models import Job, JobCandidate
from app.storage import StorageUnavailable, job_prefix
from tests.conftest import both_backends, set_auth_user
from tests.job_seed import auth, put_file, seed_job
from tests.test_receive_results import Computer, detail, start_test


async def job_keys(app, job_id: int) -> list[str]:
    """The names of the job's files, without the job's part of the key."""
    keys = await app.state.storage.list_keys(f"{job_id}-")
    return sorted(key.split("/", 1)[1] for key in keys)


async def candidate_row(app, job_id: int, recipe: str) -> JobCandidate:
    async with app.state.session_maker() as db:
        query = select(JobCandidate).where(JobCandidate.job_id == job_id, JobCandidate.recipe == recipe)
        return (await db.execute(query)).scalar_one()


@both_backends
@pytest.mark.asyncio
async def test_a_backend_saves_lists_and_deletes(app_instance, tmp_path) -> None:
    storage = app_instance.state.storage
    for name, key in (("a", "1-5/inputs.npy"), ("b", "12-5/fp32-00000000.onnx")):
        (tmp_path / name).write_bytes(b"x")
        await storage.save(tmp_path / name, key)

    assert await storage.exists("1-5/inputs.npy")
    assert sorted(await storage.list_keys()) == ["1-5/inputs.npy", "12-5/fp32-00000000.onnx"]
    assert await storage.list_keys("1-") == ["1-5/inputs.npy"]

    await storage.delete(["1-5/inputs.npy", "1-5/never-there"])

    assert not await storage.exists("1-5/inputs.npy")
    assert await storage.list_keys() == ["12-5/fp32-00000000.onnx"]


@both_backends
@pytest.mark.asyncio
async def test_files_are_stored_under_the_job_and_its_creation_time(
    client: AsyncClient, app_instance
) -> None:
    computer, _ = await start_test(client)

    await computer.put_inputs()
    await computer.put_model("fp32")

    async with app_instance.state.session_maker() as db:
        created_at = (await db.execute(select(Job.created_at))).scalar_one()
    prefix = f"{computer.job_id}-{int(created_at.timestamp())}{created_at.microsecond:06d}/"
    assert job_prefix(computer.job_id, created_at) == prefix
    inputs, model = sorted(await app_instance.state.storage.list_keys(), key=lambda k: ".onnx" in k)
    assert inputs == prefix + "inputs.npy"
    assert re.fullmatch(re.escape(prefix) + r"fp32-[0-9a-f]{8}\.onnx", model)
    assert (await candidate_row(app_instance, computer.job_id, "fp32")).artifact_path == model


@both_backends
@pytest.mark.asyncio
async def test_a_model_is_saved_without_the_job_locked_and_dropped_if_then_refused(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    computer, _ = await start_test(client)
    await computer.put_inputs()
    storage = app_instance.state.storage
    real_save = storage.save

    async def _cancel_after_saving(src_path, key) -> None:
        await real_save(src_path, key)
        # Answers only if the upload holds no lock on the job row.
        resp = await client.post(f"/api/v1/jobs/{computer.job_id}/cancel")
        assert resp.json()["status"] == "cancelled"

    monkeypatch.setattr(storage, "save", _cancel_after_saving)

    resp = await computer.put_model("fp32")

    assert (resp.status_code, resp.json()["error"]) == (409, "job_not_active")
    assert await job_keys(app_instance, computer.job_id) == []
    assert (await candidate_row(app_instance, computer.job_id, "fp32")).artifact_path is None


@both_backends
@pytest.mark.asyncio
async def test_of_two_uploads_of_one_model_only_the_first_to_finish_stays(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    computer, pi = await start_test(client)
    await computer.put_inputs()
    storage = app_instance.state.storage
    real_save = storage.save

    async def _other_upload_after_saving(src_path, key) -> None:
        await real_save(src_path, key)
        monkeypatch.setattr(storage, "save", real_save)
        assert (await computer.put_model("fp32", b"the other")).json() == {"stored": True}

    monkeypatch.setattr(storage, "save", _other_upload_after_saving)

    resp = await computer.put_model("fp32", b"the first")

    assert resp.json() == {"stored": False}
    assert len(await job_keys(app_instance, computer.job_id)) == 2  # the images and one model
    assert await pi.download((await pi.take_work())["artifact_url"]) == b"the other"


@contextmanager
def _saving_fails(app) -> Iterator[None]:
    """Nothing can be written: the disk is gone, or the bucket cannot be reached."""
    if app.state.settings.storage_backend == "local":

        def _move(*args: object) -> None:
            raise OSError("disk gone")

        with pytest.MonkeyPatch.context() as broken:
            broken.setattr(storage_module.shutil, "move", _move)
            yield
        return

    def _unreachable(**kwargs: object) -> None:
        raise EndpointConnectionError(endpoint_url=app.state.settings.s3_endpoint_url)

    events = app.state.storage.client.meta.events
    events.register("before-send.s3.PutObject", _unreachable, unique_id="broken")
    try:
        yield
    finally:
        events.unregister("before-send.s3.PutObject", unique_id="broken")


@both_backends
@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["inputs", "model"])
async def test_a_storage_failure_is_a_503_and_changes_nothing(
    client: AsyncClient, app_instance, what: str
) -> None:
    computer, _ = await start_test(client)
    if what == "model":
        await computer.put_inputs()

    async def _upload() -> object:
        return await (computer.put_inputs() if what == "inputs" else computer.put_model("fp32"))

    before = await detail(client, computer)
    with _saving_fails(app_instance):
        resp = await _upload()

    assert (resp.status_code, resp.json()["error"]) == (503, "storage_unavailable")
    assert await detail(client, computer) == before
    assert (await candidate_row(app_instance, computer.job_id, "fp32")).artifact_path is None
    assert (await _upload()).json() == {"stored": True}  # still open


@both_backends
@pytest.mark.asyncio
async def test_a_download_the_storage_cannot_answer_is_a_503(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, pi_token, job_id, _ = await seed_job(client, app_instance, ["waiting"])

    async def _exists(key: str) -> bool:
        raise StorageUnavailable()

    monkeypatch.setattr(app_instance.state.storage, "exists", _exists)

    resp = await client.get(f"/api/v1/jobs/{job_id}/inputs", headers=auth(pi_token))

    assert (resp.status_code, resp.json()["error"]) == (503, "storage_unavailable")


@pytest.mark.asyncio
async def test_a_row_holding_an_absolute_path_still_downloads(
    client: AsyncClient, app_instance
) -> None:
    _, pi_token, job_id, (cand_id,) = await seed_job(client, app_instance, ["completed"])
    old = app_instance.state.settings.artifact_dir / str(job_id) / "fp32.onnx"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"old model")
    async with app_instance.state.session_maker() as db:
        await db.execute(
            update(JobCandidate).where(JobCandidate.id == cand_id).values(artifact_path=str(old))
        )
        await db.commit()

    for path, headers in (("artifact", auth(pi_token)), ("download", {})):
        resp = await client.get(f"/api/v1/jobs/{job_id}/candidates/{cand_id}/{path}", headers=headers)
        assert (resp.status_code, resp.content) == (200, b"old model")
        assert resp.headers["content-disposition"] == 'attachment; filename="fp32.onnx"'


@both_backends
@pytest.mark.asyncio
async def test_a_missing_file_is_a_404_on_every_download(client: AsyncClient, app_instance) -> None:
    _, pi_token, job_id, (cand_id,) = await seed_job(client, app_instance, ["completed"])
    storage = app_instance.state.storage
    await storage.delete(await storage.list_keys())

    for path, headers, error in (
        (f"candidates/{cand_id}/artifact", auth(pi_token), "candidate_not_found"),
        (f"candidates/{cand_id}/download", {}, "candidate_not_found"),
        ("inputs", auth(pi_token), "inputs_not_found"),
    ):
        resp = await client.get(
            f"/api/v1/jobs/{job_id}/{path}", headers=headers, follow_redirects=False
        )
        assert (resp.status_code, resp.json()["error"]) == (404, error)


@pytest.mark.parametrize("storage_backend", ["s3"], indirect=True)
@pytest.mark.asyncio
async def test_a_download_redirects_to_a_one_hour_link(client: AsyncClient, app_instance) -> None:
    _, pi_token, job_id, (cand_id,) = await seed_job(client, app_instance, ["completed"])
    settings = app_instance.state.settings
    key = (await candidate_row(app_instance, job_id, "fp32")).artifact_path

    for path, headers in (("artifact", auth(pi_token)), ("download", {})):
        resp = await client.get(
            f"/api/v1/jobs/{job_id}/candidates/{cand_id}/{path}",
            headers=headers,
            follow_redirects=False,
        )
        assert resp.status_code == 302
        link = urlsplit(resp.headers["location"])
        # The bucket is in the path, not in the host name.
        assert f"{link.scheme}://{link.netloc}" == settings.s3_endpoint_url
        assert link.path == f"/{settings.s3_bucket}/{key}"
        query = parse_qs(link.query)
        assert query["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
        assert query["X-Amz-Expires"] == ["3600"]
        assert query["response-content-disposition"] == ['attachment; filename="fp32.onnx"']

        download = await client.get(resp.headers["location"])
        assert (download.status_code, download.content) == (200, b"model")
        assert download.headers["content-disposition"] == 'attachment; filename="fp32.onnx"'


@pytest.mark.parametrize("storage_backend", ["s3"], indirect=True)
@pytest.mark.asyncio
async def test_a_busy_bucket_is_tried_three_times(app_instance) -> None:
    storage = app_instance.state.storage
    tries = []

    class _Body:
        def stream(self):
            yield b"<Error><Code>SlowDown</Code><Message>slow down</Message></Error>"

    def _slow_down(request, **kwargs: object) -> AWSResponse:
        tries.append(request.url)
        return AWSResponse(request.url, 503, {}, _Body())

    storage.client.meta.events.register("before-send.s3", _slow_down)

    with pytest.raises(StorageUnavailable):
        await storage.list_keys()
    assert len(tries) == 3


@pytest.mark.parametrize("storage_backend", ["s3"], indirect=True)
@pytest.mark.asyncio
async def test_listing_and_deleting_cover_more_than_one_page(app_instance) -> None:
    storage = app_instance.state.storage
    keys = [f"1-5/{n:04d}" for n in range(1001)]  # a bucket answers 1000 at a time
    for key in keys:
        storage.client.put_object(Bucket=app_instance.state.settings.s3_bucket, Key=key, Body=b"x")

    assert await storage.list_keys("1-") == keys
    await storage.delete(keys)
    assert await storage.list_keys() == []


@pytest.mark.parametrize("storage_backend", ["s3"], indirect=True)
@pytest.mark.asyncio
async def test_bucket_calls_do_not_stop_the_server(app_instance) -> None:
    storage = app_instance.state.storage
    await put_file(app_instance, "1-5/inputs.npy", b"x")
    path = app_instance.state.settings.artifact_dir / "tmp" / "again"
    path.write_bytes(b"x")
    storage.client.meta.events.register("before-send.s3", lambda **kwargs: time.sleep(0.3))

    for call in (
        lambda: storage.save(path, "1-5/again"),
        lambda: storage.exists("1-5/inputs.npy"),
        lambda: storage.list_keys(),
        lambda: storage.delete(["1-5/inputs.npy"]),
    ):
        ticks = 0

        async def _tick() -> None:
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)
                ticks += 1

        ticker = asyncio.create_task(_tick())
        await call()
        ticker.cancel()
        assert ticks >= 5


@pytest.mark.parametrize("storage_backend", ["s3"], indirect=True)
@pytest.mark.asyncio
async def test_the_s3_secret_is_never_logged(
    client: AsyncClient, app_instance, capture_json_logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    computer, _ = await start_test(client)
    monkeypatch.setattr(logging.getLogger(), "level", logging.DEBUG)

    with _saving_fails(app_instance):
        await computer.put_inputs()

    logged = "\n".join(capture_json_logs.raw_lines)
    assert capture_json_logs.events("storage_failed") and "botocore" in logged
    assert app_instance.state.settings.s3_secret_access_key not in logged


@both_backends
@pytest.mark.asyncio
async def test_a_model_is_kept_when_the_outcome_of_its_commit_is_unknown(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    computer, _ = await start_test(client)
    await computer.put_inputs()
    storage = app_instance.state.storage
    real_save, real_commit = storage.save, AsyncSession.commit

    async def _commit_then_lose_the_answer(session: AsyncSession) -> None:
        await real_commit(session)
        raise ConnectionError("connection lost during commit")

    async def _break_the_next_commit(src_path, key) -> None:
        await real_save(src_path, key)
        monkeypatch.setattr(AsyncSession, "commit", _commit_then_lose_the_answer)

    monkeypatch.setattr(storage, "save", _break_the_next_commit)

    with pytest.raises(ConnectionError):
        await computer.put_model("fp32")
    monkeypatch.undo()

    key = (await candidate_row(app_instance, computer.job_id, "fp32")).artifact_path
    assert key is not None and await storage.exists(key)


@pytest.mark.parametrize("storage_backend", ["s3"], indirect=True)
@pytest.mark.asyncio
async def test_no_transaction_is_open_while_the_bucket_is_asked(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transaction left open would hold its row locks for as long as the bucket takes."""
    computer, _ = await start_test(client)
    await computer.put_inputs()
    _, pi_token, job_id, (cand_id,) = await seed_job(client, app_instance, ["completed"], user="bob")
    set_auth_user(app_instance, "bob")
    storage = app_instance.state.storage
    real_exists = storage.exists
    open_transactions = []

    async def _count_open_transactions(key: str) -> bool:
        async with app_instance.state.engine.connect() as conn:
            query = text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND state LIKE 'idle in transaction%'"
            )
            open_transactions.append((await conn.execute(query)).scalar_one())
        return await real_exists(key)

    monkeypatch.setattr(storage, "exists", _count_open_transactions)

    for call in (
        lambda: client.get(f"/api/v1/agent/jobs/{computer.job_id}", headers=auth(computer.token)),
        lambda: computer.put_model("fp32"),
        lambda: client.get(
            f"/api/v1/jobs/{job_id}/candidates/{cand_id}/artifact", headers=auth(pi_token)
        ),
        lambda: client.get(f"/api/v1/jobs/{job_id}/inputs", headers=auth(pi_token)),
        lambda: client.get(f"/api/v1/jobs/{job_id}/candidates/{cand_id}/download"),
    ):
        open_transactions.clear()
        assert (await call()).status_code == 200
        assert open_transactions == [0]


@pytest.mark.parametrize("storage_backend", ["s3"], indirect=True)
@pytest.mark.asyncio
async def test_a_bucket_that_is_not_there_is_not_a_missing_file(app_instance) -> None:
    storage = app_instance.state.storage
    storage.bucket = "no-such-bucket"

    with pytest.raises(StorageUnavailable):
        await storage.exists("1-5/inputs.npy")


@pytest.mark.parametrize("storage_backend", ["s3"], indirect=True)
@pytest.mark.asyncio
async def test_the_bucket_libraries_log_no_credentials_at_debug(app_instance) -> None:
    settings = app_instance.state.settings
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    stream = io.StringIO()
    try:
        setup_logging(replace(settings, log_level="DEBUG"))
        root.addHandler(logging.StreamHandler(stream))
        storage = app_instance.state.storage
        await storage.list_keys()  # a signed request
        storage.download_response("1-5/inputs.npy", "inputs.npy")  # a signed link
    finally:
        root.handlers[:], root.level = handlers, level

    logged = stream.getvalue()
    assert settings.s3_access_key_id not in logged
    assert "Signature" not in logged
