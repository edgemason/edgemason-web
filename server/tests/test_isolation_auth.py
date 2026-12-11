from httpx import AsyncClient
import pytest

from tests.conftest import pair_device, set_auth_user


@pytest.mark.asyncio
async def test_signed_in_as_user_a_cannot_access_user_b_device(
    client: AsyncClient,
    app_instance,
    fixture_report: dict,
) -> None:
    b_device_id, b_token = await pair_device(client, "user_b")

    up = await client.post(
        f"/api/v1/devices/{b_device_id}/reports",
        json=fixture_report,
        headers={"Authorization": f"Bearer {b_token}"},
    )
    assert up.status_code == 202

    set_auth_user(app_instance, "user_a")
    api_resp = await client.get(f"/api/v1/devices/{b_device_id}")
    assert api_resp.status_code == 404

    html_resp = await client.get(f"/devices/{b_device_id}")
    assert html_resp.status_code == 404
