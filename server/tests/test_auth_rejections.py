from types import SimpleNamespace

from httpx import AsyncClient
import pytest

from app.auth import _get_clerk_client
from tests.conftest import set_auth_user


class _FakeClerk:
    def __init__(self, *, is_signed_in: bool, payload: dict | None = None) -> None:
        self._state = SimpleNamespace(is_signed_in=is_signed_in, payload=payload)

    def authenticate_request(self, request, options):
        return self._state


@pytest.mark.asyncio
async def test_missing_cookie_html_redirects_to_sign_in(
    client: AsyncClient,
    app_instance,
) -> None:
    set_auth_user(app_instance, None)
    resp = await client.get("/api/v1/devices", headers={"Accept": "text/html"}, follow_redirects=False)
    assert resp.status_code == 307
    assert resp.headers["location"] == "/sign-in"


@pytest.mark.asyncio
async def test_missing_cookie_json_returns_401(
    client: AsyncClient,
    app_instance,
) -> None:
    set_auth_user(app_instance, None)
    resp = await client.get("/api/v1/devices", headers={"Accept": "application/json"})
    assert resp.status_code == 401
    assert resp.json()["detail"] == "not_signed_in"


@pytest.mark.asyncio
async def test_bad_signature_returns_401(
    client: AsyncClient,
    app_instance,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_auth_user(app_instance, None)
    monkeypatch.setattr(
        "app.auth._get_clerk_client",
        lambda _settings: _FakeClerk(is_signed_in=False),
    )
    resp = await client.get(
        "/api/v1/devices",
        cookies={"__session": "bad.jwt.signature"},
        headers={"Accept": "application/json"},
    )
    assert resp.status_code == 401
    assert resp.json()["detail"] == "not_signed_in"


@pytest.mark.asyncio
async def test_expired_session_returns_401(
    client: AsyncClient,
    app_instance,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_auth_user(app_instance, None)
    monkeypatch.setattr(
        "app.auth._get_clerk_client",
        lambda _settings: _FakeClerk(is_signed_in=False),
    )
    resp = await client.get(
        "/api/v1/jobs",
        cookies={"__session": "expired.jwt.token"},
        headers={"Accept": "application/json"},
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_unverified_email_returns_403(
    client: AsyncClient,
    app_instance,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_auth_user(app_instance, None)
    monkeypatch.setattr(
        "app.auth._get_clerk_client",
        lambda _settings: _FakeClerk(
            is_signed_in=True,
            payload={
                "sub": "user_unverified",
                "email": "unverified@example.com",
                "email_verified": False,
            },
        ),
    )
    resp = await client.get(
        "/api/v1/devices",
        cookies={"__session": "valid.jwt.unverified"},
        headers={"Accept": "application/json"},
    )
    assert resp.status_code == 403
    assert resp.json()["detail"] == "email_not_verified"
