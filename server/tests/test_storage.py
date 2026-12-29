"""All job files go through one storage interface (spec P11 §5.1-§5.3)."""

import re

from httpx import AsyncClient
import pytest
from sqlalchemy import select, update

from app import storage as storage_module
from app.models import Job, JobCandidate
from app.storage import StorageUnavailable, job_prefix
from tests.job_seed import auth, seed_job
from tests.test_receive_results import Computer, detail, start_test


async def job_keys(app, job_id: int) -> list[str]:
    """The names of the job's files, without the job's part of the key."""
    keys = await app.state.storage.list_keys(f"{job_id}-")
    return sorted(key.split("/", 1)[1] for key in keys)


async def candidate_row(app, job_id: int, recipe: str) -> JobCandidate:
    async with app.state.session_maker() as db:
        query = select(JobCandidate).where(JobCandidate.job_id == job_id, JobCandidate.recipe == recipe)
        return (await db.execute(query)).scalar_one()


@pytest.mark.asyncio
async def test_the_local_backend_saves_lists_and_deletes(app_instance, tmp_path) -> None:
    storage = app_instance.state.storage
    for name, key in (("a", "1-5/inputs.npy"), ("b", "12-5/fp32-00000000.onnx")):
        (tmp_path / name).write_bytes(b"x")
        await storage.save(tmp_path / name, key)

    assert not (tmp_path / "a").exists()  # consumed
    assert await storage.exists("1-5/inputs.npy")
    assert sorted(await storage.list_keys()) == ["1-5/inputs.npy", "12-5/fp32-00000000.onnx"]
    assert await storage.list_keys("1-") == ["1-5/inputs.npy"]

    await storage.delete(["1-5/inputs.npy", "1-5/never-there"])

    assert not await storage.exists("1-5/inputs.npy")
    assert await storage.list_keys() == ["12-5/fp32-00000000.onnx"]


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


def _disk_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def _move(*args: object) -> None:
        raise OSError("disk gone")

    monkeypatch.setattr(storage_module.shutil, "move", _move)


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["inputs", "model"])
async def test_a_storage_failure_is_a_503_and_changes_nothing(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    computer, _ = await start_test(client)
    if what == "model":
        await computer.put_inputs()

    async def _upload() -> object:
        return await (computer.put_inputs() if what == "inputs" else computer.put_model("fp32"))

    before = await detail(client, computer)
    with monkeypatch.context() as broken:
        _disk_fails(broken)
        resp = await _upload()

    assert (resp.status_code, resp.json()["error"]) == (503, "storage_unavailable")
    assert await detail(client, computer) == before
    assert (await candidate_row(app_instance, computer.job_id, "fp32")).artifact_path is None
    assert (await _upload()).json() == {"stored": True}  # still open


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
