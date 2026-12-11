from types import SimpleNamespace

from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.models import User
from tests.conftest import set_auth_user


class _FakeClerk:
    def __init__(self, payload: dict) -> None:
        self._state = SimpleNamespace(is_signed_in=True, payload=payload)

    def authenticate_request(self, request, options):
        return self._state


@pytest.mark.asyncio
async def test_valid_clerk_session_authenticates_and_returns_user(
    client: AsyncClient,
    app_instance,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_auth_user(app_instance, None)
    monkeypatch.setattr(
        "app.auth._get_clerk_client",
        lambda _settings: _FakeClerk(
            payload={
                "sub": "user_clerk_42",
                "email": "mayank@example.com",
                "email_verified": True,
            }
        ),
    )

    resp = await client.get(
        "/api/v1/devices",
        cookies={"__session": "valid.jwt.token"},
        headers={"Accept": "application/json"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"devices": []}

    async with app_instance.state.session_maker() as db:
        row = (
            await db.execute(select(User).where(User.clerk_user_id == "user_clerk_42"))
        ).scalar_one()
        assert row.email == "mayank@example.com"
        assert row.email_verified is True
        assert len(row.account_salt) == 32
