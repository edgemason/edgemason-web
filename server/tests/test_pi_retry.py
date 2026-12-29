"""A Pi that dies mid-benchmark gets its model again, 3 times, then the test goes on (P1-P3, P5-P8)."""

from dataclasses import replace

from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.models import JobCandidate
from tests.conftest import pair_device
from tests.job_seed import auth, measurement, seed_job


@pytest.fixture
def no_rate_limit(app_instance) -> None:
    app_instance.state.settings = replace(app_instance.state.settings, rate_limit_enabled=False)


async def _poll(client: AsyncClient, device_id: int, token: str):
    return await client.get(f"/api/v1/devices/{device_id}/work", headers=auth(token))


async def _candidate(app, cand_id: int) -> JobCandidate:
    async with app.state.session_maker() as db:
        return (await db.execute(select(JobCandidate).where(JobCandidate.id == cand_id))).scalar_one()


@pytest.mark.asyncio
async def test_p1_dead_candidate_requeued_on_next_poll(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    device_id, token, job_id, cids = await seed_job(client, app_instance, ["waiting"])
    assert (await _poll(client, device_id, token)).status_code == 200
    first_started = (await _candidate(app_instance, cids[0])).benchmark_started_at
    capture_json_logs.clear()

    again = await _poll(client, device_id, token)

    assert again.json()["candidate_id"] == cids[0]
    cand = await _candidate(app_instance, cids[0])
    assert cand.retry_count == 1
    assert cand.benchmark_started_at > first_started
    [event] = capture_json_logs.events("candidate_requeued")
    assert (event["job_id"], event["candidate_id"], event["device_id"]) == (job_id, cids[0], device_id)
    assert (event["recipe"], event["retry_count"]) == ("fp32", 1)


@pytest.mark.asyncio
async def test_p2_fifth_poll_skips_candidate_after_3_retries(
    client: AsyncClient, app_instance, capture_json_logs, no_rate_limit
) -> None:
    device_id, token, job_id, cids = await seed_job(client, app_instance, ["waiting", "waiting"])
    for _ in range(4):
        assert (await _poll(client, device_id, token)).json()["candidate_id"] == cids[0]
    capture_json_logs.clear()

    fifth = await _poll(client, device_id, token)

    assert fifth.json()["candidate_id"] == cids[1]
    cand = await _candidate(app_instance, cids[0])
    assert (cand.status, cand.skip_reason, cand.retry_count) == ("skipped", "device_stopped_responding", 3)
    [event] = capture_json_logs.events("candidate_dropped")
    assert (event["job_id"], event["candidate_id"], event["retry_count"]) == (job_id, cids[0], 3)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("states", "expected"),
    [(["completed", "waiting"], "succeeded"), (["skipped", "waiting"], "failed")],
)
async def test_p3_dropping_the_last_candidate_finishes_the_job_in_that_poll(
    client: AsyncClient, app_instance, capture_json_logs, no_rate_limit, states, expected
) -> None:
    device_id, token, job_id, cids = await seed_job(client, app_instance, states)
    for _ in range(4):
        assert (await _poll(client, device_id, token)).json()["candidate_id"] == cids[1]
    capture_json_logs.clear()

    assert (await _poll(client, device_id, token)).status_code == 204

    assert (await client.get(f"/api/v1/jobs/{job_id}")).json()["status"] == expected
    [finished] = capture_json_logs.events("job_finished")
    assert finished["status"] == expected


@pytest.mark.asyncio
async def test_p5_another_devices_poll_leaves_this_candidate_alone(
    client: AsyncClient, app_instance
) -> None:
    _, _, _, cids = await seed_job(client, app_instance, ["on_pi"])
    other_device, other_token = await pair_device(client, "bob")

    assert (await _poll(client, other_device, other_token)).status_code == 204

    cand = await _candidate(app_instance, cids[0])
    assert (cand.status, cand.retry_count) == ("running", 0)


@pytest.mark.asyncio
async def test_p6_dead_candidate_in_cancelled_job_is_not_requeued(
    client: AsyncClient, app_instance
) -> None:
    device_id, token, _, cids = await seed_job(client, app_instance, ["on_pi"], status="cancelled")

    assert (await _poll(client, device_id, token)).status_code == 204

    cand = await _candidate(app_instance, cids[0])
    assert (cand.status, cand.retry_count) == ("running", 0)


@pytest.mark.asyncio
async def test_p7_late_result_for_a_requeued_candidate_is_rejected(
    client: AsyncClient, app_instance, no_rate_limit
) -> None:
    # Two dead candidates: the poll requeues both but hands out only the first.
    device_id, token, job_id, cids = await seed_job(client, app_instance, ["on_pi", "on_pi"])
    assert (await _poll(client, device_id, token)).json()["candidate_id"] == cids[0]

    late = await client.post(
        f"/api/v1/jobs/{job_id}/candidates/{cids[1]}/measurement", json=measurement(), headers=auth(token)
    )

    assert late.status_code == 409
    assert late.json()["error"] == "stale_measurement"
    assert (await _candidate(app_instance, cids[1])).latency_p50_ms is None


@pytest.mark.asyncio
async def test_p8_rate_limited_poll_recovers_nothing(client: AsyncClient, app_instance) -> None:
    app_instance.state.settings = replace(app_instance.state.settings, rl_work_per_min=1)
    device_id, token, _, cids = await seed_job(client, app_instance, ["waiting"])
    assert (await _poll(client, device_id, token)).status_code == 200

    assert (await _poll(client, device_id, token)).status_code == 429

    cand = await _candidate(app_instance, cids[0])
    assert (cand.status, cand.retry_count) == ("running", 0)
