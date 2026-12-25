from httpx import AsyncClient
import pytest

from tests.job_seed import auth, measurement, seed_job


@pytest.mark.asyncio
async def test_no_fit_preserves_candidates_and_notes_limit(client: AsyncClient, app_instance) -> None:
    device_id, token, job_id, _ = await seed_job(client, app_instance, ["waiting"] * 5)

    for _ in range(5):
        work = (await client.get(f"/api/v1/devices/{device_id}/work", headers=auth(token))).json()
        resp = await client.post(
            f"/api/v1/jobs/{job_id}/candidates/{work['candidate_id']}/measurement",
            json={**measurement(), "peak_memory_mb": 900.0},
            headers=auth(token),
        )
        assert resp.status_code == 202

    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["status"] == "no_fit"
    assert "limit_memory_mb" in detail["progress_label"]
    assert [c["status"] for c in detail["candidates"]] == ["completed"] * 5
