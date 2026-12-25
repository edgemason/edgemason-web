"""What is deleted and what is kept for good (R1-R4)."""

from httpx import AsyncClient
import pytest

from tests.test_receive_results import Computer, Pi, detail, start_test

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
