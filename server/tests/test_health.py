from __future__ import annotations

import asyncio
import time

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import set_auth_user


@pytest.mark.asyncio
async def test_h1_healthz_ok_runs_select_1(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_sql: list[str] = []
    orig_execute = AsyncSession.execute

    async def _spy_execute(self, statement, *args, **kwargs):
        seen_sql.append(str(statement))
        return await orig_execute(self, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", _spy_execute)

    resp = await client.get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert isinstance(body["db_latency_ms"], (int, float))
    assert body["worker"] == "disabled"
    assert any("SELECT 1" in sql.upper() for sql in seen_sql)


@pytest.mark.asyncio
async def test_h2_healthz_db_error_hides_message_and_logs(
    client: AsyncClient, capture_json_logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _boom(self, *args, **kwargs):
        raise RuntimeError("secret-db-password-leak")

    monkeypatch.setattr(AsyncSession, "execute", _boom)
    capture_json_logs.clear()

    resp = await client.get("/healthz")
    assert resp.status_code == 503
    assert "secret-db-password-leak" not in resp.text
    body = resp.json()
    assert body["status"] == "error"
    assert body["db"] == "unreachable"

    failed = capture_json_logs.events("healthcheck_failed")
    assert len(failed) == 1
    assert failed[0]["db"] == "unreachable"
    assert failed[0]["error_type"] == "RuntimeError"


@pytest.mark.asyncio
async def test_h3_healthz_db_slow_times_out_under_3s(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _slow(self, *args, **kwargs):
        await asyncio.sleep(5.0)

    monkeypatch.setattr(AsyncSession, "execute", _slow)
    t0 = time.monotonic()
    resp = await client.get("/healthz")
    elapsed = time.monotonic() - t0
    assert resp.status_code == 503
    assert resp.json()["db"] == "timeout"
    assert elapsed < 3.0


@pytest.mark.asyncio
async def test_h4_healthz_pool_exhausted_times_out_under_3s(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _HungCM:
        async def __aenter__(self):
            await asyncio.sleep(5.0)
            return self

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(app_instance.state, "session_maker", lambda: _HungCM())
    t0 = time.monotonic()
    resp = await client.get("/healthz")
    elapsed = time.monotonic() - t0
    assert resp.status_code == 503
    assert resp.json()["db"] == "timeout"
    assert elapsed < 3.0


@pytest.mark.asyncio
async def test_h5_healthz_recovers_after_timeout(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    orig_execute = AsyncSession.execute
    should_hang = True

    async def _maybe_slow(self, statement, *args, **kwargs):
        if should_hang:
            await asyncio.sleep(5.0)
        return await orig_execute(self, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", _maybe_slow)
    r1 = await client.get("/healthz")
    assert r1.status_code == 503
    assert r1.json()["db"] == "timeout"

    should_hang = False
    r2 = await client.get("/healthz")
    assert r2.status_code == 200
    assert r2.json()["db"] == "ok"


@pytest.mark.asyncio
async def test_h6_stopped_worker_fails_healthz_and_livez_and_logs_once(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    async def _crash():
        raise RuntimeError("worker boom")

    task = asyncio.create_task(_crash())
    try:
        await task
    except RuntimeError:
        pass

    app_instance.state.cleanup_task = task
    capture_json_logs.clear()

    h1 = await client.get("/healthz")
    l1 = await client.get("/livez")
    h2 = await client.get("/healthz")
    l2 = await client.get("/livez")

    assert h1.status_code == 503
    assert h1.json()["worker"] == "stopped"
    assert l1.status_code == 503
    assert l1.json() == {"status": "error", "worker": "stopped"}
    assert h2.status_code == 503
    assert l2.status_code == 503

    stopped_events = capture_json_logs.events("worker_stopped")
    assert len(stopped_events) == 1


@pytest.mark.asyncio
async def test_h7_livez_ignores_db(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _broken_maker():
        raise RuntimeError("db down")

    monkeypatch.setattr(app_instance.state, "session_maker", _broken_maker)
    resp = await client.get("/livez")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "worker": "disabled"}


@pytest.mark.asyncio
async def test_h8_healthz_rate_limit_60_per_ip_no_db_on_429(
    app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_calls = 0
    orig_execute = AsyncSession.execute

    async def _spy_execute(self, statement, *args, **kwargs):
        nonlocal db_calls
        db_calls += 1
        return await orig_execute(self, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", _spy_execute)

    async with AsyncClient(
        transport=ASGITransport(app=app_instance, client=("198.51.100.10", 12345)),
        base_url="http://testserver",
    ) as c1, AsyncClient(
        transport=ASGITransport(app=app_instance, client=("198.51.100.20", 12345)),
        base_url="http://testserver",
    ) as c2:
        for _ in range(60):
            r = await c1.get("/healthz")
            assert r.status_code == 200

        before_429 = db_calls
        blocked = await c1.get("/healthz")
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers
        assert db_calls == before_429

        other = await c2.get("/healthz")
        assert other.status_code == 200


@pytest.mark.asyncio
async def test_h9_health_access_log_noise_filter(
    client: AsyncClient, capture_json_logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    capture_json_logs.clear()
    assert (await client.get("/livez")).status_code == 200
    assert (await client.get("/healthz")).status_code == 200
    assert capture_json_logs.events("http_request") == []

    async def _boom(self, *args, **kwargs):
        raise RuntimeError("db err")

    monkeypatch.setattr(AsyncSession, "execute", _boom)
    assert (await client.get("/healthz")).status_code == 503
    http_events = capture_json_logs.events("http_request")
    assert len(http_events) == 1
    assert http_events[0]["path"] == "/healthz"
    assert http_events[0]["status"] == 503


@pytest.mark.asyncio
async def test_h10_health_endpoints_unauthenticated(
    client: AsyncClient, app_instance
) -> None:
    set_auth_user(app_instance, None)
    assert (await client.get("/livez")).status_code == 200
    assert (await client.get("/healthz")).status_code == 200
