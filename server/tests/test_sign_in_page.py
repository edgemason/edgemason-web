from httpx import AsyncClient
import pytest

from tests.conftest import set_auth_user


@pytest.mark.asyncio
async def test_sign_in_page_renders_clerk_sdk_and_mount(
    client: AsyncClient,
    app_instance,
) -> None:
    set_auth_user(app_instance, None)
    resp = await client.get("/sign-in")
    assert resp.status_code == 200
    assert "clerk.browser.js" in resp.text
    assert '<div id="sign-in"></div>' in resp.text
