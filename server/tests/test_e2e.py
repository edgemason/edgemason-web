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
        headers={"X-Dev-User": "alice"},
    )
    assert devices_resp.status_code == 200
    devices = devices_resp.json()["devices"]
    assert len(devices) == 1
    expected_name = fixture_report["device"]["hostname"]
    assert devices[0]["name"] == expected_name
    assert devices[0]["status"] == fixture_report["verdict"]["status"]

    # Check GET / HTML contains device name and any WARN/BLOCK codes from the fixture
    html_resp = await client.get("/?u=alice")
    assert html_resp.status_code == 200
    html = html_resp.text
    assert expected_name in html
    for finding in fixture_report["verdict"]["findings"]:
        assert finding["code"] in html

    # Check HTMX detail fragment
    frag_resp = await client.get(
        f"/devices/{device_id}",
        headers={"X-Dev-User": "alice"},
    )
    assert frag_resp.status_code == 200
    assert fixture_report["device"]["model"] in frag_resp.text
