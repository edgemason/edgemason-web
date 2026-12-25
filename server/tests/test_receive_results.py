"""Models, test images, skips and failures arrive from the user's computer (U1-U7)."""

import asyncio
from dataclasses import replace

from httpx import AsyncClient, Response
import pytest
from sqlalchemy import select

from app.models import Job
from tests.conftest import pair_device, set_auth_user
from tests.job_seed import auth, measurement
from tests.test_start_test import create_job, scan_token

GOOD = {"accuracy": "0.9", "accuracy_top5": "0.99", "accuracy_drop": "0.01"}


class Computer:
    """The agent, as the server sees it."""

    def __init__(self, client: AsyncClient, job_id: int, token: str) -> None:
        self.client, self.job_id, self.token = client, job_id, token
        self.url = f"/api/v1/agent/jobs/{job_id}"

    async def put_inputs(self, data: bytes = b"inputs") -> Response:
        return await self.client.put(
            f"{self.url}/inputs", files={"file": ("inputs.npy", data)}, headers=auth(self.token)
        )

    async def put_model(self, recipe: str, data: bytes = b"model", **numbers: str) -> Response:
        return await self.client.put(
            f"{self.url}/candidates/{recipe}",
            files={"file": (f"{recipe}.onnx", data)},
            data={**GOOD, **numbers},
            headers=auth(self.token),
        )

    async def outcome(self, recipe: str, status: str = "skipped", reason: str = "too_big") -> Response:
        return await self.client.post(
            f"{self.url}/candidates/{recipe}/outcome",
            json={"status": status, "reason": reason},
            headers=auth(self.token),
        )

    async def fail(self, reason: str) -> Response:
        return await self.client.post(f"{self.url}/fail", json={"reason": reason}, headers=auth(self.token))

    async def progress(self, step: str = "building") -> Response:
        return await self.client.post(f"{self.url}/progress", json={"step": step}, headers=auth(self.token))

    async def job(self) -> dict:
        resp = await self.client.get(self.url, headers=auth(self.token))
        assert resp.status_code == 200, resp.text
        return resp.json()


class Pi:
    def __init__(self, client: AsyncClient, device_id: int, token: str) -> None:
        self.client, self.device_id, self.token = client, device_id, token

    async def take_work(self) -> dict | None:
        resp = await self.client.get(f"/api/v1/devices/{self.device_id}/work", headers=auth(self.token))
        if resp.status_code == 204:
            return None
        assert resp.status_code == 200, resp.text
        return resp.json()

    async def download(self, url: str) -> bytes:
        resp = await self.client.get(url, headers=auth(self.token))
        assert resp.status_code == 200, resp.text
        return resp.content

    async def report(self, work: dict, **result: object) -> None:
        resp = await self.client.post(
            f"/api/v1/jobs/{work['job_id']}/candidates/{work['candidate_id']}/measurement",
            json={**measurement(), **result},
            headers=auth(self.token),
        )
        assert resp.status_code == 202, resp.text

    async def measure_all(self) -> list[str]:
        measured = []
        while (work := await self.take_work()) is not None:
            await self.report(work)
            measured.append(work["recipe"])
        return measured


async def start_test(client: AsyncClient) -> tuple[Computer, Pi]:
    device_id, device_token = await pair_device(client, "alice")
    job_id = await create_job(client, device_id)
    token = await scan_token(client, job_id)
    return Computer(client, job_id, token), Pi(client, device_id, device_token)


async def detail(client: AsyncClient, computer: Computer) -> dict:
    return (await client.get(f"/api/v1/jobs/{computer.job_id}")).json()


@pytest.mark.asyncio
async def test_u1_model_is_refused_until_the_inputs_are_there(client: AsyncClient) -> None:
    computer, pi = await start_test(client)
    await computer.progress()

    early = await computer.put_model("fp32")
    assert (early.status_code, early.json()["error"]) == (409, "inputs_missing")
    assert await pi.take_work() is None

    assert (await computer.put_inputs(b"the images")).status_code == 200
    assert (await computer.put_model("fp32", b"the model")).status_code == 200

    assert (await computer.job())["inputs_uploaded"] is True
    work = await pi.take_work()
    assert work["recipe"] == "fp32"
    assert await pi.download(work["inputs_url"]) == b"the images"
    assert await pi.download(work["artifact_url"]) == b"the model"


@pytest.mark.asyncio
async def test_a_result_starts_the_job_even_if_no_progress_call_arrived(client: AsyncClient) -> None:
    computer, pi = await start_test(client)

    await computer.put_inputs()
    await computer.put_model("fp32")

    assert (await pi.take_work())["recipe"] == "fp32"


@pytest.mark.asyncio
async def test_u2_uploading_a_candidate_again_changes_nothing(client: AsyncClient) -> None:
    computer, pi = await start_test(client)
    await computer.put_inputs(b"first images")
    await computer.put_model("fp32", b"first", accuracy="0.5")
    work = await pi.take_work()

    again = await computer.put_model("fp32", b"second", accuracy="0.1")
    assert again.status_code == 200
    images_again = await computer.put_inputs(b"other images")
    assert images_again.status_code == 200

    (fp32,) = [c for c in (await detail(client, computer))["candidates"] if c["recipe"] == "fp32"]
    assert (fp32["status"], fp32["accuracy"]) == ("running", 0.5)
    assert await pi.download(work["artifact_url"]) == b"first"
    assert await pi.download(work["inputs_url"]) == b"first images"


@pytest.mark.asyncio
async def test_inputs_can_be_replaced_while_no_model_has_arrived(client: AsyncClient) -> None:
    computer, pi = await start_test(client)

    await computer.put_inputs(b"first")
    await computer.put_inputs(b"second")
    await computer.put_model("fp32")

    assert await pi.download((await pi.take_work())["inputs_url"]) == b"second"


def _files(app) -> list[str]:
    return sorted(p.name for p in app.state.settings.artifact_dir.rglob("*") if p.is_file())


async def _put_model_while(computer: Computer, during) -> Response:
    """Upload fp32 in two halves, running `during` while the server waits for the second."""
    whole = computer.client.build_request(
        "PUT",
        f"{computer.url}/candidates/fp32",
        files={"file": ("fp32.onnx", b"m" * 100_000)},
        data=GOOD,
        headers=auth(computer.token),
    )
    body = whole.read()

    async def _halves():
        yield body[: len(body) // 2]
        await during()
        yield body[len(body) // 2 :]

    return await asyncio.wait_for(
        computer.client.put(whole.url, content=_halves(), headers=whole.headers), timeout=10
    )


@pytest.mark.asyncio
async def test_u3_cancel_during_an_upload_leaves_no_file(client: AsyncClient, app_instance) -> None:
    computer, _ = await start_test(client)
    await computer.put_inputs()

    async def _cancel() -> None:
        # Answers only because the upload holds no lock while the file arrives.
        resp = await client.post(f"/api/v1/jobs/{computer.job_id}/cancel")
        assert resp.json()["status"] == "cancelled"

    resp = await _put_model_while(computer, _cancel)

    assert (resp.status_code, resp.json()["error"]) == (409, "job_not_active")
    assert _files(app_instance) == ["inputs.npy"]
    job = await detail(client, computer)
    assert job["status"] == "cancelled"
    assert all(c["accuracy"] is None for c in job["candidates"])


@pytest.mark.asyncio
async def test_u4_too_large_files_are_refused_and_leave_nothing(client: AsyncClient, app_instance) -> None:
    computer, _ = await start_test(client)
    app_instance.state.settings = replace(
        app_instance.state.settings,
        max_model_upload_bytes=1000,
        max_inputs_upload_bytes=1000,
        multipart_overhead_bytes=4000,
    )

    for size in (2000, 10_000):  # over the limit once streamed, and over it by its declared length
        resp = await computer.put_inputs(b"x" * size)
        assert (resp.status_code, resp.json()["error"]) == (413, "payload_too_large")
    assert _files(app_instance) == []

    await computer.put_inputs()
    for size in (2000, 10_000):
        resp = await computer.put_model("fp32", b"x" * size)
        assert (resp.status_code, resp.json()["error"]) == (413, "payload_too_large")
    assert _files(app_instance) == ["inputs.npy"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "numbers",
    [
        {"accuracy": "nan"},
        {"accuracy": "1.5"},
        {"accuracy": "-0.1"},
        {"accuracy": "lots"},
        {"accuracy_top5": "inf"},
        {"accuracy_drop": "-1.5"},
        {"accuracy_drop": "1.5"},
        {"accuracy_drop": "nan"},
    ],
)
async def test_u4_impossible_numbers_are_refused(
    client: AsyncClient, app_instance, numbers: dict[str, str]
) -> None:
    computer, _ = await start_test(client)
    await computer.put_inputs()

    resp = await computer.put_model("fp32", **numbers)

    assert (resp.status_code, resp.json()["error"]) == (422, "invalid_accuracy")
    assert _files(app_instance) == ["inputs.npy"]


@pytest.mark.asyncio
async def test_accuracy_top5_is_optional_and_a_model_may_be_better_than_the_original(
    client: AsyncClient,
) -> None:
    computer, _ = await start_test(client)
    await computer.put_inputs()

    resp = await client.put(
        f"{computer.url}/candidates/fp32",
        files={"file": ("fp32.onnx", b"model")},
        data={"accuracy": "1", "accuracy_drop": "-1"},
        headers=auth(computer.token),
    )

    assert resp.status_code == 200, resp.text
    fp32 = (await detail(client, computer))["candidates"][0]
    assert (fp32["accuracy"], fp32["accuracy_top5"], fp32["accuracy_drop"]) == (1, None, -1)


@pytest.mark.asyncio
async def test_u5_job_waits_for_the_rest_then_picks_the_right_winner(
    client: AsyncClient, capture_json_logs
) -> None:
    computer, pi = await start_test(client)
    await computer.progress("validating")
    await computer.put_inputs()
    await computer.put_model("fp32")
    await computer.put_model("int8_full")
    # Both are over the 20 ms limit.
    for _ in range(2):
        await pi.report(await pi.take_work(), p50_ms=30.0)

    job = await detail(client, computer)
    assert (job["status"], job["winner_recipe"]) == ("running", None)

    for recipe in ("int8_k4", "int8_k2", "int8_k1"):
        await computer.put_model(recipe)
    assert (await detail(client, computer))["scan"] == {"state": "complete"}
    assert await pi.measure_all() == ["int8_k1", "int8_k2", "int8_k4"]  # order of rows

    job = await detail(client, computer)
    assert (job["status"], job["winner_recipe"]) == ("succeeded", "int8_k1")
    assert len(capture_json_logs.events("job_finished")) == 1


@pytest.mark.asyncio
async def test_u6_a_skip_as_the_last_open_result_finishes_the_job(
    client: AsyncClient, capture_json_logs
) -> None:
    computer, pi = await start_test(client)
    await computer.put_inputs()
    await computer.put_model("fp32")
    for recipe in ("int8_full", "int8_k1", "int8_k2"):
        assert (await computer.outcome(recipe)).status_code == 200
    await pi.measure_all()
    assert (await detail(client, computer))["status"] == "running"

    assert (await computer.outcome("int8_k4", "failed", "quantize_error")).status_code == 200

    job = await detail(client, computer)
    assert (job["status"], job["winner_recipe"]) == ("succeeded", "fp32")
    by_recipe = {c["recipe"]: c for c in job["candidates"]}
    assert (by_recipe["int8_k1"]["status"], by_recipe["int8_k1"]["skip_reason"]) == ("skipped", "too_big")
    assert (by_recipe["int8_k4"]["status"], by_recipe["int8_k4"]["failure_reason"]) == (
        "failed",
        "quantize_error",
    )
    assert len(capture_json_logs.events("job_finished")) == 1


@pytest.mark.asyncio
async def test_u6_nothing_built_fails_the_job_even_without_a_progress_call(
    client: AsyncClient, capture_json_logs
) -> None:
    computer, _ = await start_test(client)

    for i, recipe in enumerate(("fp32", "int8_full", "int8_k1", "int8_k2", "int8_k4")):
        assert (await computer.outcome(recipe, "skipped" if i else "failed")).status_code == 200

    job = await detail(client, computer)
    assert (job["status"], job["failure_reason"]) == ("failed", "all_candidates_failed")
    assert len(capture_json_logs.events("job_finished")) == 1


@pytest.mark.asyncio
async def test_outcome_leaves_a_delivered_or_reported_candidate_alone(client: AsyncClient) -> None:
    computer, _ = await start_test(client)
    await computer.put_inputs()
    await computer.put_model("fp32")
    await computer.outcome("int8_k1", "skipped", "first")

    assert (await computer.outcome("fp32", "failed")).status_code == 200
    assert (await computer.outcome("int8_k1", "failed", "second")).status_code == 200
    assert (await computer.put_model("int8_k1")).status_code == 200

    by_recipe = {c["recipe"]: c for c in (await detail(client, computer))["candidates"]}
    assert by_recipe["fp32"]["status"] == "pending"
    assert (by_recipe["int8_k1"]["status"], by_recipe["int8_k1"]["skip_reason"]) == ("skipped", "first")
    assert by_recipe["int8_k1"]["accuracy"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["computer", "pi"])
async def test_u7_the_last_outcome_and_the_last_measurement_at_once_finish_once(
    client: AsyncClient, app_instance, capture_json_logs, first: str
) -> None:
    computer, pi = await start_test(client)
    await computer.put_inputs()
    await computer.put_model("fp32")
    for recipe in ("int8_full", "int8_k1", "int8_k2"):
        await computer.outcome(recipe)
    work = await pi.take_work()

    async with app_instance.state.session_maker() as db:
        await db.execute(select(Job).where(Job.id == computer.job_id).with_for_update())
        # Both requests queue on the job lock, in this order.
        requests = [computer.outcome("int8_k4"), pi.report(work)]
        if first == "pi":
            requests.reverse()
        tasks = []
        for request in requests:
            tasks.append(asyncio.create_task(request))
            await asyncio.sleep(0.2)
        await db.commit()
    await asyncio.wait_for(asyncio.gather(*tasks), timeout=10)

    job = await detail(client, computer)
    assert (job["status"], job["winner_recipe"]) == ("succeeded", "fp32")
    assert len(capture_json_logs.events("job_finished")) == 1
    assert len(capture_json_logs.events("scan_completed")) == 1


@pytest.mark.asyncio
async def test_fail_ends_the_whole_job(client: AsyncClient, capture_json_logs) -> None:
    computer, pi = await start_test(client)
    await computer.put_inputs()
    await computer.put_model("fp32")

    too_long = await computer.fail("x" * 501)
    assert too_long.status_code == 422
    resp = await computer.fail("corrupt image calibration/cat/1.png")

    assert resp.status_code == 200, resp.text
    job = await detail(client, computer)
    assert (job["status"], job["failure_reason"]) == ("failed", "corrupt image calibration/cat/1.png")
    assert job["progress_label"] == "failed"
    assert await pi.take_work() is None
    (finished,) = capture_json_logs.events("job_finished")
    assert finished["status"] == "failed"

    again = await computer.fail("again")
    assert (again.status_code, again.json()["error"]) == (409, "job_not_active")
    assert len(capture_json_logs.events("job_finished")) == 1


@pytest.mark.asyncio
async def test_t4_every_agent_endpoint_refuses_a_cancelled_job(client: AsyncClient) -> None:
    computer, _ = await start_test(client)
    await client.post(f"/api/v1/jobs/{computer.job_id}/cancel")

    responses = [
        await client.get(computer.url, headers=auth(computer.token)),
        await computer.progress(),
        await computer.put_inputs(),
        await computer.put_model("fp32"),
        await computer.outcome("fp32"),
        await computer.fail("boom"),
    ]

    assert [(r.status_code, r.json()["error"]) for r in responses] == [(409, "job_not_active")] * 6


@pytest.mark.asyncio
async def test_uploads_and_scan_completion_are_logged(client: AsyncClient, capture_json_logs) -> None:
    computer, _ = await start_test(client)
    await computer.put_inputs()
    capture_json_logs.clear()

    await computer.put_model("fp32", b"12345")
    await computer.put_model("fp32", b"12345")  # a repeat logs nothing
    for recipe in ("int8_full", "int8_k1", "int8_k2"):
        await computer.outcome(recipe)
    assert capture_json_logs.events("scan_completed") == []
    await computer.put_model("int8_k4", b"123")
    await computer.outcome("int8_k4")

    uploads = capture_json_logs.events("candidate_uploaded")
    assert [(e["level"], e["job_id"], e["recipe"], e["size_bytes"]) for e in uploads] == [
        ("INFO", computer.job_id, "fp32", 5),
        ("INFO", computer.job_id, "int8_k4", 3),
    ]
    (completed,) = capture_json_logs.events("scan_completed")
    assert (completed["level"], completed["job_id"]) == ("INFO", computer.job_id)
    assert len(capture_json_logs.events("scan_started")) == 1
