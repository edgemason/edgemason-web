from __future__ import annotations

import asyncio
from dataclasses import replace

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import func, select, update

from app.models import Job
from tests.conftest import pair_device


def _job_payload(device_id: int, *, latency: int = 20) -> dict:
    return {
        "device_id": device_id,
        "limit_latency_ms": latency,
        "limit_memory_mb": 500,
        "limit_accuracy_drop": 0.05,
    }


@pytest.mark.asyncio
async def test_q8_active_job_cap(app_instance, client: AsyncClient) -> None:
    device_id, _ = await pair_device(client, "alice")
    for _ in range(2):
        assert (await client.post("/api/v1/jobs", json=_job_payload(device_id))).status_code == 201

    blocked = await client.post("/api/v1/jobs", json=_job_payload(device_id))
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "too_many_active_jobs"
    assert int(blocked.headers["Retry-After"]) == 30


@pytest.mark.asyncio
async def test_q9_finished_job_frees_active_slot(app_instance, client: AsyncClient) -> None:
    device_id, _ = await pair_device(client, "alice")

    j1 = (await client.post("/api/v1/jobs", json=_job_payload(device_id))).json()["job_id"]
    assert (await client.post("/api/v1/jobs", json=_job_payload(device_id))).status_code == 201

    async with app_instance.state.session_maker() as db:
        await db.execute(update(Job).where(Job.id == j1).values(status="succeeded"))
        await db.commit()

    assert (await client.post("/api/v1/jobs", json=_job_payload(device_id))).status_code == 201


@pytest.mark.asyncio
async def test_q10_daily_job_limit(app_instance, client: AsyncClient) -> None:
    device_id, _ = await pair_device(client, "alice")

    for _ in range(15):
        resp = await client.post("/api/v1/jobs", json=_job_payload(device_id))
        assert resp.status_code == 201
        job_id = resp.json()["job_id"]
        async with app_instance.state.session_maker() as db:
            await db.execute(update(Job).where(Job.id == job_id).values(status="succeeded"))
            await db.commit()

    blocked = await client.post("/api/v1/jobs", json=_job_payload(device_id))
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "job_daily_limit"
    assert int(blocked.headers["Retry-After"]) >= 1


@pytest.mark.asyncio
async def test_q11_concurrent_job_creates_serialized_by_user_lock(
    app_instance, client: AsyncClient
) -> None:
    device_id, _ = await pair_device(client, "alice")
    assert (await client.post("/api/v1/jobs", json=_job_payload(device_id))).status_code == 201

    async def _post_concurrent():
        async with AsyncClient(transport=ASGITransport(app=app_instance), base_url="http://testserver") as ac:
            return await ac.post("/api/v1/jobs", json=_job_payload(device_id))

    r2, r3 = await asyncio.gather(_post_concurrent(), _post_concurrent())
    assert sorted([r2.status_code, r3.status_code]) == [201, 429]

    async with app_instance.state.session_maker() as db:
        active_count = (
            await db.execute(
                select(func.count()).select_from(Job).where(Job.status.in_(["pending", "running"]))
            )
        ).scalar_one()
    assert active_count == 2


@pytest.mark.asyncio
async def test_q12_idempotent_job_creation_sequential_and_concurrent(
    app_instance, client: AsyncClient
) -> None:
    device_id, _ = await pair_device(client, "alice")

    payload = _job_payload(device_id)
    headers = {"Idempotency-Key": "job-key-123"}

    r1, r2 = await asyncio.gather(
        client.post("/api/v1/jobs", json=payload, headers=headers),
        client.post("/api/v1/jobs", json=payload, headers=headers),
    )
    assert sorted([r1.status_code, r2.status_code]) == [200, 201]
    assert r1.json()["job_id"] == r2.json()["job_id"]

    # Sequential repeat also returns 200 with the same job_id.
    r3 = await client.post("/api/v1/jobs", json=payload, headers=headers)
    assert r3.status_code == 200
    assert r3.json()["job_id"] == r1.json()["job_id"]

    async with app_instance.state.session_maker() as db:
        total_jobs = (await db.execute(select(func.count()).select_from(Job))).scalar_one()
    assert total_jobs == 1


@pytest.mark.asyncio
async def test_q13_idempotency_mismatch_and_invalid_key(
    app_instance, client: AsyncClient
) -> None:
    device_id, _ = await pair_device(client, "alice")

    bad = await client.post(
        "/api/v1/jobs",
        json=_job_payload(device_id),
        headers={"Idempotency-Key": "bad key with spaces!"},
    )
    assert bad.status_code == 400
    assert bad.json()["error"] == "invalid_idempotency_key"

    ok = await client.post(
        "/api/v1/jobs",
        json=_job_payload(device_id, latency=20),
        headers={"Idempotency-Key": "valid_key-1"},
    )
    assert ok.status_code == 201

    conflict = await client.post(
        "/api/v1/jobs",
        json=_job_payload(device_id, latency=99),
        headers={"Idempotency-Key": "valid_key-1"},
    )
    assert conflict.status_code == 422
    assert conflict.json()["error"] == "idempotency_key_reused"


@pytest.mark.asyncio
async def test_q14_master_switch_off_skips_quotas_keeps_idempotency(
    app_instance, client: AsyncClient
) -> None:
    device_id, _ = await pair_device(client, "alice")
    app_instance.state.settings = replace(
        app_instance.state.settings,
        rate_limit_enabled=False,
    )

    # Exceed active job quota (2) -> allowed when master switch is off.
    created = [
        await client.post("/api/v1/jobs", json=_job_payload(device_id), headers={"Idempotency-Key": key})
        for key in ("k1", "k2", "k3")
    ]
    assert [r.status_code for r in created] == [201, 201, 201]

    # Idempotency still applies when master switch is off.
    dup = await client.post("/api/v1/jobs", json=_job_payload(device_id), headers={"Idempotency-Key": "k1"})
    assert dup.status_code == 200
    assert dup.json()["job_id"] == created[0].json()["job_id"]
