from httpx import AsyncClient
import pytest

from tests.conftest import set_auth_user


@pytest.mark.asyncio
async def test_dashboard_renders_user_button_when_signed_in(
    client: AsyncClient,
    app_instance,
) -> None:
    set_auth_user(app_instance, "alice")
    resp = await client.get("/")
    assert resp.status_code == 200
    assert '<div id="user-button"' in resp.text
