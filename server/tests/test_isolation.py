from httpx import AsyncClient
import pytest

from tests.conftest import pair_device, set_auth_user


@pytest.mark.asyncio
async def test_cross_owner_read_returns_404(
    client: AsyncClient,
    app_instance,
    fixture_report: dict,
) -> None:
    device_id, token = await pair_device(client, "alice")

    up = await client.post(
        f"/api/v1/devices/{device_id}/reports",
        json=fixture_report,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert up.status_code == 202

    # Owner can read
    set_auth_user(app_instance, "alice")
    alice_get = await client.get(f"/api/v1/devices/{device_id}")
    assert alice_get.status_code == 200

    # Other user gets 404 (not 403)
    set_auth_user(app_instance, "bob")
    bob_get = await client.get(f"/api/v1/devices/{device_id}")
    assert bob_get.status_code == 404

    bob_list = await client.get("/api/v1/devices")
    assert bob_list.status_code == 200
    assert bob_list.json() == {"devices": []}
