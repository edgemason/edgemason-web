"""Starting a test: no files, a token for the computer, and what the job page says."""

import asyncio

from httpx import ASGITransport, AsyncClient
import pytest

from app.main import create_app
from tests.conftest import pair_device, set_auth_user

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
