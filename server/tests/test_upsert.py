import asyncio
from types import SimpleNamespace

from httpx import AsyncClient
import pytest
from sqlalchemy import func, select

from app.auth.upsert import upsert_user
from app.models import User
from tests.conftest import set_auth_user


class _FakeClerk:
    def __init__(self, payload: dict) -> None:
        self._state = SimpleNamespace(is_signed_in=True, payload=payload)

    def authenticate_request(self, request, options):
        return self._state


@pytest.mark.asyncio
async def test_lazy_upsert_creates_once_and_updates_email(
    client: AsyncClient,
    app_instance,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_auth_user(app_instance, None)

    monkeypatch.setattr(
        "app.auth._get_clerk_client",
        lambda _settings: _FakeClerk(
            payload={
                "sub": "user_upsert_1",
                "email": "first@example.com",
                "email_verified": True,
            }
        ),
    )
    r1 = await client.get("/api/v1/devices", cookies={"__session": "tok1"})
    assert r1.status_code == 200

    async with app_instance.state.session_maker() as db:
        u1 = (
            await db.execute(select(User).where(User.clerk_user_id == "user_upsert_1"))
        ).scalar_one()
        first_id = u1.id
        first_salt = u1.account_salt
        assert len(first_salt) == 32
        assert u1.email == "first@example.com"

    monkeypatch.setattr(
        "app.auth._get_clerk_client",
        lambda _settings: _FakeClerk(
            payload={
                "sub": "user_upsert_1",
                "email": "renamed@example.com",
                "email_verified": True,
            }
        ),
    )
    r2 = await client.get("/api/v1/devices", cookies={"__session": "tok2"})
    assert r2.status_code == 200

    async with app_instance.state.session_maker() as db:
        count = (
            await db.execute(
                select(func.count()).select_from(User).where(User.clerk_user_id == "user_upsert_1")
            )
        ).scalar_one()
        assert count == 1
        u2 = (
            await db.execute(select(User).where(User.clerk_user_id == "user_upsert_1"))
        ).scalar_one()
        assert u2.id == first_id
        assert u2.account_salt == first_salt
        assert u2.email == "renamed@example.com"


@pytest.mark.asyncio
async def test_upsert_race(app_instance) -> None:
    async def _run_once() -> tuple[int, bytes]:
        async with app_instance.state.session_maker() as db:
            user = await upsert_user(
                db,
                clerk_user_id="user_upsert_race",
                email="race@example.com",
                email_verified=True,
            )
            return user.id, user.account_salt

    (id1, salt1), (id2, salt2) = await asyncio.gather(_run_once(), _run_once())
    assert id1 == id2
    assert salt1 == salt2
    assert len(salt1) == 32

    async with app_instance.state.session_maker() as db:
        count = (
            await db.execute(
                select(func.count()).select_from(User).where(User.clerk_user_id == "user_upsert_race")
            )
        ).scalar_one()
        assert count == 1
