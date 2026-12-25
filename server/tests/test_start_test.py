"""Starting a test: no files, a token for the computer, and what the job page says."""

import asyncio
from datetime import UTC, datetime, timedelta
import hashlib

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select, text

from app.main import create_app
from app.models import Job
from tests.conftest import pair_device, set_auth_user
from tests.job_seed import seed_job

RECIPES = ["fp32", "int8_k1", "int8_k2", "int8_k4", "int8_full"]


def job_payload(device_id: int, **overrides) -> dict:
    return {
        "device_id": device_id,
        "limit_latency_ms": 20,
        "limit_memory_mb": 500,
        "limit_accuracy_drop": 0.05,
        **overrides,
    }


async def create_job(client: AsyncClient, device_id: int) -> int:
    resp = await client.post("/api/v1/jobs", json=job_payload(device_id))
    assert resp.status_code == 201, resp.text
    return resp.json()["job_id"]


@pytest.mark.asyncio
async def test_job_is_created_from_limits_alone_with_five_open_candidates(client: AsyncClient) -> None:
    device_id, _ = await pair_device(client, "alice")

    resp = await client.post("/api/v1/jobs", json=job_payload(device_id))

    assert resp.status_code == 201, resp.text
    assert set(resp.json()) == {"job_id", "status"}
    assert resp.json()["status"] == "pending"
    detail = (await client.get(f"/api/v1/jobs/{resp.json()['job_id']}")).json()
    assert [(c["recipe"], c["status"], c["download_url"]) for c in detail["candidates"]] == [
        (recipe, "pending", None) for recipe in RECIPES
    ]
    assert (detail["progress_current"], detail["progress_total"]) == (0, 8)


@pytest.mark.asyncio
async def test_a_running_server_leaves_a_new_job_waiting_for_the_computer(app_instance) -> None:
    app = create_app(app_instance.state.settings)
    async with app.router.lifespan_context(app):
        set_auth_user(app, "alice")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as ac:
            device_id, _ = await pair_device(ac, "alice")
            job_id = await create_job(ac, device_id)
            await asyncio.sleep(1.0)

            detail = (await ac.get(f"/api/v1/jobs/{job_id}")).json()
            assert detail["status"] == "pending"
            assert (await ac.get("/livez")).json() == {"status": "ok", "worker": "disabled"}


async def scan_token(client: AsyncClient, job_id: int) -> str:
    resp = await client.post(f"/api/v1/jobs/{job_id}/scan-token")
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


@pytest.mark.asyncio
async def test_t2_token_is_returned_once_and_only_its_hash_is_stored_and_never_logged(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    device_id, _ = await pair_device(client, "alice")
    job_id = await create_job(client, device_id)
    capture_json_logs.clear()

    resp = await client.post(f"/api/v1/jobs/{job_id}/scan-token")

    assert resp.status_code == 200
    token = resp.json()["token"]
    assert token.startswith("st_") and len(token) >= 40
    lifetime = datetime.fromisoformat(resp.json()["expires_at"]) - datetime.now(UTC)
    assert timedelta(hours=23, minutes=59) < lifetime <= timedelta(hours=24)

    async with app_instance.state.session_maker() as db:
        row = (await db.execute(text("SELECT jobs::text FROM jobs"))).scalar_one()
        stored = (await db.execute(select(Job.scan_token_hash))).scalar_one()
    assert token not in row
    assert stored == hashlib.sha256(token.encode()).digest()

    assert token not in "\n".join(capture_json_logs.raw_lines)
    (issued,) = capture_json_logs.events("scan_token_issued")
    assert issued["level"] == "INFO"
    assert issued["job_id"] == job_id
    assert isinstance(issued["user_id"], int)


@pytest.mark.asyncio
async def test_t3_no_token_for_another_users_job_or_a_finished_one(client: AsyncClient, app_instance) -> None:
    device_id, _ = await pair_device(client, "alice")
    job_id = await create_job(client, device_id)

    set_auth_user(app_instance, "bob")
    other = await client.post(f"/api/v1/jobs/{job_id}/scan-token")
    assert (other.status_code, other.json()["error"]) == (404, "job_not_found")

    set_auth_user(app_instance, "alice")
    await client.post(f"/api/v1/jobs/{job_id}/cancel")
    finished = await client.post(f"/api/v1/jobs/{job_id}/scan-token")
    assert (finished.status_code, finished.json()["error"]) == (409, "job_not_active")


@pytest.mark.asyncio
async def test_no_token_once_the_computer_has_delivered_everything(client: AsyncClient, app_instance) -> None:
    states = ["waiting", "on_pi", "completed", "skipped", "completed"]
    _, _, job_id, _ = await seed_job(client, app_instance, states)

    resp = await client.post(f"/api/v1/jobs/{job_id}/scan-token")

    assert (resp.status_code, resp.json()["error"]) == (409, "scan_already_complete")
