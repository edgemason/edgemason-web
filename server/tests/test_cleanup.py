"""What is deleted and what is kept for good (R1-R4)."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import os
import time

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import update

from app import cleanup
from app.cleanup import run_cleanup, run_cleanup_loop
from app.main import create_app
from app.models import Job, JobCandidate
from tests.job_seed import auth, measurement
from tests.test_receive_results import Computer, Pi, detail, start_test
from tests.test_start_test import create_job, job_payload

OTHER_RECIPES = ["int8_k1", "int8_k2", "int8_k4", "int8_full"]


def inputs_file(app, job_id: int):
    return app.state.settings.artifact_dir / str(job_id) / "inputs.npy"


async def deliver_fp32_only(computer: Computer) -> None:
    """The computer sends everything: one model, four skips."""
    await computer.put_inputs()
    await computer.put_model("fp32", b"the model")
    for recipe in OTHER_RECIPES:
        await computer.outcome(recipe)


async def assert_downloadable(client: AsyncClient, computer: Computer, expected: dict[str, bytes]) -> None:
    urls = {
        c["recipe"]: c["download_url"]
        for c in (await detail(client, computer))["candidates"]
        if c["download_url"]
    }
    assert set(urls) == set(expected)
    for recipe, url in urls.items():
        resp = await client.get(url)
        assert (resp.status_code, resp.content) == (200, expected[recipe]), resp.text


@pytest.mark.asyncio
@pytest.mark.parametrize(("latency_ms", "outcome"), [(10.0, "succeeded"), (999.0, "no_fit")])
async def test_r1_a_measured_job_drops_the_images_and_keeps_the_models(
    client: AsyncClient, app_instance, capture_json_logs, latency_ms: float, outcome: str
) -> None:
    computer, pi = await start_test(client)
    await deliver_fp32_only(computer)
    work = await pi.take_work()
    assert inputs_file(app_instance, computer.job_id).exists()

    await pi.report(work, p50_ms=latency_ms)

    assert (await detail(client, computer))["status"] == outcome
    assert not inputs_file(app_instance, computer.job_id).exists()
    await assert_downloadable(client, computer, {"fp32": b"the model"})
    assert [(e["job_id"], e["reason"]) for e in capture_json_logs.events("job_files_deleted")] == [
        (computer.job_id, "job_ended")
    ]


@pytest.mark.asyncio
async def test_r1_a_job_the_computer_fails_drops_the_images(client: AsyncClient, app_instance) -> None:
    computer, _ = await start_test(client)
    await computer.put_inputs()

    await computer.fail("corrupt image")

    assert not inputs_file(app_instance, computer.job_id).exists()


@pytest.mark.asyncio
async def test_r1_a_job_ending_on_a_skip_drops_the_images(client: AsyncClient, app_instance) -> None:
    computer, _ = await start_test(client)
    await computer.put_inputs()

    for recipe in ["fp32", *OTHER_RECIPES]:
        await computer.outcome(recipe)

    assert (await detail(client, computer))["status"] == "failed"
    assert not inputs_file(app_instance, computer.job_id).exists()


@pytest.mark.asyncio
async def test_r1_a_cancelled_job_drops_the_images_and_keeps_measured_models(
    client: AsyncClient, app_instance
) -> None:
    computer, pi = await start_test(client)
    await computer.put_inputs()
    await computer.put_model("fp32", b"the model")
    await pi.report(await pi.take_work())

    await client.post(f"/api/v1/jobs/{computer.job_id}/cancel")

    assert not inputs_file(app_instance, computer.job_id).exists()
    await assert_downloadable(client, computer, {"fp32": b"the model"})


async def clean(app) -> None:
    await run_cleanup(app.state.session_maker, app.state.settings.artifact_dir)


async def age(app, job_id: int, *, created: timedelta | None = None, finished: timedelta | None = None) -> None:
    """Move a job into the past."""
    now = datetime.now(UTC)
    values = {}
    if created is not None:
        values["created_at"] = now - created
    if finished is not None:
        values["finished_at"] = now - finished
    async with app.state.session_maker() as db:
        await db.execute(update(Job).where(Job.id == job_id).values(**values))
        await db.commit()


def job_files(app, job_id: int) -> list[str]:
    job_dir = app.state.settings.artifact_dir / str(job_id)
    return sorted(str(p.relative_to(job_dir)) for p in job_dir.rglob("*"))


async def cancelled_with_one_measured_and_one_unmeasured(
    client: AsyncClient,
) -> tuple[Computer, Pi]:
    computer, pi = await start_test(client)
    await computer.put_inputs()
    await computer.put_model("fp32", b"measured")
    await pi.report(await pi.take_work())
    await computer.put_model("int8_k1", b"never measured")
    await client.post(f"/api/v1/jobs/{computer.job_id}/cancel")
    return computer, pi


@pytest.mark.asyncio
async def test_r2_an_old_job_keeps_its_details_results_and_measured_models(
    client: AsyncClient, app_instance
) -> None:
    computer, _ = await cancelled_with_one_measured_and_one_unmeasured(client)
    job_dir = app_instance.state.settings.artifact_dir / str(computer.job_id)
    # Leftovers of the old server-side optimizer.
    (job_dir / "_samples_cache").mkdir()
    (job_dir / "_samples_cache" / "eval_tensors.npy").write_bytes(b"old")
    (job_dir / "inputs.npy").write_bytes(b"left behind")
    await age(app_instance, computer.job_id, created=timedelta(days=366), finished=timedelta(days=365))
    before = await detail(client, computer)

    await clean(app_instance)

    assert await detail(client, computer) == before
    await assert_downloadable(client, computer, {"fp32": b"measured"})
    assert job_files(app_instance, computer.job_id) == ["fp32.onnx"]


@pytest.mark.asyncio
async def test_r2_unmeasured_models_stay_for_a_day(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    computer, _ = await cancelled_with_one_measured_and_one_unmeasured(client)

    await age(app_instance, computer.job_id, finished=timedelta(hours=23))
    await clean(app_instance)
    assert job_files(app_instance, computer.job_id) == ["fp32.onnx", "int8_k1.onnx"]

    capture_json_logs.clear()
    await age(app_instance, computer.job_id, finished=timedelta(hours=25))
    await clean(app_instance)
    assert job_files(app_instance, computer.job_id) == ["fp32.onnx"]
    assert [(e["job_id"], e["reason"]) for e in capture_json_logs.events("job_files_deleted")] == [
        (computer.job_id, "unmeasured")
    ]


@pytest.mark.asyncio
async def test_r2_a_measurement_after_its_model_is_gone_is_refused(
    client: AsyncClient, app_instance
) -> None:
    computer, pi = await start_test(client)
    await computer.put_inputs()
    await computer.put_model("fp32")
    work = await pi.take_work()
    await client.post(f"/api/v1/jobs/{computer.job_id}/cancel")
    await age(app_instance, computer.job_id, finished=timedelta(days=2))
    await clean(app_instance)

    resp = await client.post(
        f"/api/v1/jobs/{work['job_id']}/candidates/{work['candidate_id']}/measurement",
        json=measurement(),
        headers=auth(pi.token),
    )

    assert (resp.status_code, resp.json()["error"]) == (409, "stale_measurement")
    assert all(c["status"] != "completed" for c in (await detail(client, computer))["candidates"])


@pytest.mark.asyncio
async def test_r2_a_running_job_is_left_alone(client: AsyncClient, app_instance) -> None:
    computer, _ = await start_test(client)
    await computer.put_inputs()
    await computer.put_model("fp32")
    await age(app_instance, computer.job_id, created=timedelta(days=6))

    await clean(app_instance)

    assert job_files(app_instance, computer.job_id) == ["fp32.onnx", "inputs.npy"]


@pytest.mark.asyncio
async def test_r3_a_test_unfinished_after_7_days_is_closed_and_frees_its_slot(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    computer, pi = await start_test(client)
    device_id = pi.device_id
    await computer.put_inputs()
    await computer.put_model("fp32", b"measured")
    await pi.report(await pi.take_work())
    never_started = await create_job(client, device_id)
    refused = await client.post("/api/v1/jobs", json=job_payload(device_id))
    assert refused.json()["error"] == "too_many_active_jobs"
    for job_id in (computer.job_id, never_started):
        await age(app_instance, job_id, created=timedelta(days=7, hours=1))
    capture_json_logs.clear()

    await clean(app_instance)

    for job_id in (computer.job_id, never_started):
        job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
        assert (job["status"], job["failure_reason"]) == (
            "failed",
            "This test wasn't finished within 7 days.",
        )
    assert job_files(app_instance, computer.job_id) == ["fp32.onnx"]
    await assert_downloadable(client, computer, {"fp32": b"measured"})
    await create_job(client, device_id)
    assert sorted(e["job_id"] for e in capture_json_logs.events("job_finished")) == [
        computer.job_id,
        never_started,
    ]


@pytest.mark.asyncio
async def test_r3_a_finished_test_is_never_closed_again(client: AsyncClient, app_instance) -> None:
    computer, pi = await start_test(client)
    await deliver_fp32_only(computer)
    await pi.report(await pi.take_work())
    await age(app_instance, computer.job_id, created=timedelta(days=30))

    await clean(app_instance)

    assert (await detail(client, computer))["status"] == "succeeded"


@pytest.mark.asyncio
async def test_r4_a_crash_between_commit_and_delete_is_finished_by_the_next_pass(
    client: AsyncClient, app_instance
) -> None:
    computer, _ = await cancelled_with_one_measured_and_one_unmeasured(client)
    await age(app_instance, computer.job_id, finished=timedelta(days=2))
    async with app_instance.state.session_maker() as db:  # as left by a crash after the commit
        await db.execute(
            update(JobCandidate)
            .where(JobCandidate.job_id == computer.job_id, JobCandidate.recipe == "int8_k1")
            .values(artifact_path=None)
        )
        await db.commit()

    await clean(app_instance)

    assert job_files(app_instance, computer.job_id) == ["fp32.onnx"]


@pytest.mark.asyncio
async def test_r4_a_folder_of_an_unknown_job_is_left_alone(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    unknown = app_instance.state.settings.artifact_dir / "999"
    unknown.mkdir(parents=True)
    (unknown / "fp32.onnx").write_bytes(b"someone's model")
    (unknown / "inputs.npy").write_bytes(b"images")

    await clean(app_instance)

    assert job_files(app_instance, 999) == ["fp32.onnx", "inputs.npy"]
    assert [e["job_id"] for e in capture_json_logs.events("cleanup_failed")] == [999]


@pytest.mark.asyncio
async def test_r4_one_failing_job_does_not_stop_the_others(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    broken, pi = await start_test(client)
    healthy = await create_job(client, pi.device_id)
    for job_id in (broken.job_id, healthy):
        await client.post(f"/api/v1/jobs/{job_id}/cancel")
    artifact_dir = app_instance.state.settings.artifact_dir
    (artifact_dir / str(broken.job_id) / "inputs.npy").mkdir(parents=True)  # cannot be unlinked
    (artifact_dir / str(healthy)).mkdir(parents=True)
    (artifact_dir / str(healthy) / "inputs.npy").write_bytes(b"images")

    await clean(app_instance)

    assert job_files(app_instance, healthy) == []
    assert [e["job_id"] for e in capture_json_logs.events("cleanup_failed")] == [broken.job_id]


@pytest.mark.asyncio
async def test_r4_old_temporary_uploads_are_deleted(client: AsyncClient, app_instance) -> None:
    tmp = app_instance.state.settings.artifact_dir / "tmp"
    tmp.mkdir(parents=True)
    for name in ("old.onnx", "new.onnx"):
        (tmp / name).write_bytes(b"x")
    two_days_ago = time.time() - 48 * 3600
    os.utime(tmp / "old.onnx", (two_days_ago, two_days_ago))

    await clean(app_instance)

    assert [p.name for p in tmp.iterdir()] == ["new.onnx"]


async def until(condition) -> None:
    for _ in range(100):
        if await condition():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached")


@pytest.mark.asyncio
async def test_a_running_server_cleans_up_at_startup_and_reports_it_in_livez(
    client: AsyncClient, app_instance
) -> None:
    computer, _ = await start_test(client)
    await age(app_instance, computer.job_id, created=timedelta(days=3))
    app = create_app(replace(app_instance.state.settings, unfinished_job_days=2))

    async def _closed() -> bool:
        return (await detail(client, computer))["status"] == "failed"

    async with app.router.lifespan_context(app):
        await until(_closed)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as ac:
            assert (await ac.get("/livez")).json() == {"status": "ok", "worker": "ok"}


@pytest.mark.asyncio
async def test_the_cleanup_repeats_every_hour_and_survives_a_failed_pass(
    client: AsyncClient, app_instance, capture_json_logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    pauses: list[float] = []
    real_sleep = asyncio.sleep

    async def _no_wait(seconds: float) -> None:
        pauses.append(seconds)
        await real_sleep(0)

    def _database_down():
        raise RuntimeError("db down")

    monkeypatch.setattr(cleanup.asyncio, "sleep", _no_wait)
    task = asyncio.create_task(
        run_cleanup_loop(_database_down, app_instance.state.settings.artifact_dir)
    )
    while len(pauses) < 2:
        await real_sleep(0.01)
    task.cancel()

    assert pauses[:2] == [3600, 3600]
    assert capture_json_logs.events("cleanup_failed")
