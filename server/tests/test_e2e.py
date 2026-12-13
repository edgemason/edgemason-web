from httpx import AsyncClient
import pytest

from tests.conftest import pair_device


@pytest.mark.asyncio
async def test_e2e_pair_report_and_dashboard(
    client: AsyncClient,
    fixture_report: dict,
) -> None:
    device_id, token = await pair_device(client, "alice")

    upload = await client.post(
        f"/api/v1/devices/{device_id}/reports",
        json=fixture_report,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert upload.status_code == 202
    assert upload.json() == {"stored": True}

    # Check API list
    devices_resp = await client.get(
        "/api/v1/devices",
    )
    assert devices_resp.status_code == 200
    devices = devices_resp.json()["devices"]
    assert len(devices) == 1
    expected_name = fixture_report["device"]["hostname"]
    assert devices[0]["name"] == expected_name
    assert devices[0]["status"] == fixture_report["verdict"]["status"]

    # Backend is JSON-only: GET / returns 404, GET /healthz returns ok, GET /api/v1/devices/{id} returns device detail
    root_resp = await client.get("/")
    assert root_resp.status_code == 404

    health_resp = await client.get("/healthz")
    assert health_resp.status_code == 200
    assert health_resp.json() == {"status": "ok"}

    detail_resp = await client.get(f"/api/v1/devices/{device_id}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["device"]["hostname"] == expected_name
    assert detail["device"]["model"] == fixture_report["device"]["model"]
