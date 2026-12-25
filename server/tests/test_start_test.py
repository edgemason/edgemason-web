"""Starting a test: no files, a token for the computer, and what the job page says."""

import asyncio
from datetime import UTC, datetime, timedelta
import hashlib

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select, text, update

from app.main import create_app
from app.models import Job
from tests.conftest import pair_device, set_auth_user
from tests.job_seed import auth, seed_job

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


@pytest.mark.asyncio
async def test_computer_reads_what_it_needs_to_prepare_the_job(
    client: AsyncClient, app_instance, fixture_report
) -> None:
    device_id, device_token = await pair_device(client, "alice")
    stored = await client.post(
        f"/api/v1/devices/{device_id}/reports", json=fixture_report, headers=auth(device_token)
    )
    assert stored.status_code == 202
    resp = await client.post("/api/v1/jobs", json=job_payload(device_id, preprocess_mode="caffe"))
    job_id = resp.json()["job_id"]
    token = await scan_token(client, job_id)
    set_auth_user(app_instance, None)  # the computer has no login

    got = await client.get(f"/api/v1/agent/jobs/{job_id}", headers=auth(token))

    assert got.status_code == 200, got.text
    assert got.json() == {
        "account_email": "alice@example.com",
        "device_name": fixture_report["device"]["hostname"],
        "preprocess_mode": "caffe",
        "ram_available_mb": fixture_report["device"]["ram_available_mb"],
        "max_model_bytes": 500 * 1024 * 1024,
        "max_inputs_bytes": 500 * 1024 * 1024,
        "inputs_uploaded": False,
        "candidates": [{"recipe": r, "status": "pending", "uploaded": False} for r in RECIPES],
    }
    async with app_instance.state.session_maker() as db:
        assert (await db.execute(select(Job.scan_last_seen_at))).scalar_one() is not None


@pytest.mark.asyncio
async def test_computer_sees_what_the_server_already_has(client: AsyncClient, app_instance) -> None:
    _, _, job_id, _ = await seed_job(client, app_instance, ["completed", "waiting", "unbuilt", "skipped", "unbuilt"])
    token = await scan_token(client, job_id)

    body = (await client.get(f"/api/v1/agent/jobs/{job_id}", headers=auth(token))).json()

    assert body["ram_available_mb"] is None
    assert body["inputs_uploaded"] is True
    assert [(c["status"], c["uploaded"]) for c in body["candidates"]] == [
        ("completed", True),
        ("pending", True),
        ("pending", False),
        ("skipped", False),
        ("pending", False),
    ]


@pytest.mark.asyncio
async def test_t1_wrong_token_and_unknown_job_get_the_same_answer(client: AsyncClient) -> None:
    device_id, _ = await pair_device(client, "alice")
    first, second = await create_job(client, device_id), await create_job(client, device_id)
    first_token, second_token = await scan_token(client, first), await scan_token(client, second)

    attempts = [
        (first, auth(second_token)),  # another job's token
        (first, auth("st_wrong")),
        (first, {}),
        (999_999, auth(first_token)),  # unknown job
    ]
    for job_id, headers in attempts:
        resp = await client.get(f"/api/v1/agent/jobs/{job_id}", headers=headers)
        body = resp.json()
        body.pop("request_id")
        assert (resp.status_code, body) == (
            401,
            {"error": "invalid_scan_token", "error_description": "Invalid scan token"},
        )
    assert (await client.get(f"/api/v1/agent/jobs/{second}", headers=auth(second_token))).status_code == 200


@pytest.mark.asyncio
async def test_t1_expired_token_says_so(client: AsyncClient, app_instance) -> None:
    device_id, _ = await pair_device(client, "alice")
    job_id = await create_job(client, device_id)
    token = await scan_token(client, job_id)
    async with app_instance.state.session_maker() as db:
        await db.execute(update(Job).values(scan_token_expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        await db.commit()

    resp = await client.get(f"/api/v1/agent/jobs/{job_id}", headers=auth(token))

    assert (resp.status_code, resp.json()["error"]) == (401, "scan_token_expired")


@pytest.mark.asyncio
async def test_t2_a_new_token_makes_the_old_one_fail_at_once(client: AsyncClient) -> None:
    device_id, _ = await pair_device(client, "alice")
    job_id = await create_job(client, device_id)
    old = await scan_token(client, job_id)
    new = await scan_token(client, job_id)

    refused = await client.get(f"/api/v1/agent/jobs/{job_id}", headers=auth(old))
    assert (refused.status_code, refused.json()["error"]) == (401, "invalid_scan_token")
    assert (await client.get(f"/api/v1/agent/jobs/{job_id}", headers=auth(new))).status_code == 200
