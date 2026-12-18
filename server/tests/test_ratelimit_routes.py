from __future__ import annotations

from dataclasses import replace
from ipaddress import ip_network
import logging
import re

import pytest
from sqlalchemy import func, select

from app.models import Device, DeviceCode
from tests.conftest import FakeClock, pair_device, set_auth_user


@pytest.mark.asyncio
async def test_e1_device_code_limit_and_reset(
    app_instance, client_from, fake_clock: FakeClock
) -> None:
    ac = client_from("198.51.100.10")
    for _ in range(10):
        resp = await ac.post("/api/v1/device/code")
        assert resp.status_code == 200

    async with app_instance.state.session_maker() as db:
        count_before = (await db.execute(select(func.count()).select_from(DeviceCode))).scalar_one()

    blocked = await ac.post("/api/v1/device/code")
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "rate_limited"
    assert int(blocked.headers["Retry-After"]) >= 1

    async with app_instance.state.session_maker() as db:
        count_after = (await db.execute(select(func.count()).select_from(DeviceCode))).scalar_one()
    assert count_after == count_before

    fake_clock.advance(3600)
    ok = await ac.post("/api/v1/device/code")
    assert ok.status_code == 200


@pytest.mark.asyncio
async def test_e2_device_code_ip_isolation(client_from, fake_clock: FakeClock) -> None:
    ac_a = client_from("198.51.100.11")
    ac_b = client_from("198.51.100.12")
    for _ in range(10):
        assert (await ac_a.post("/api/v1/device/code")).status_code == 200
    assert (await ac_a.post("/api/v1/device/code")).status_code == 429
    assert (await ac_b.post("/api/v1/device/code")).status_code == 200


@pytest.mark.asyncio
async def test_e3_device_token_slow_down_before_db(client_from, fake_clock: FakeClock) -> None:
    ac = client_from("198.51.100.20")
    for _ in range(60):
        resp = await ac.post("/api/v1/device/token", json={"device_code": "garbage"})
        assert resp.status_code == 400
        assert resp.json()["error"] == "invalid_grant"

    blocked = await ac.post("/api/v1/device/token", json={"device_code": "garbage"})
    assert blocked.status_code == 400
    assert blocked.json()["error"] == "slow_down"
    assert int(blocked.headers["Retry-After"]) >= 1


@pytest.mark.asyncio
async def test_e4_xff_spoofing_and_trusted_proxy(
    app_instance, client_from, fake_clock: FakeClock
) -> None:
    untrusted = client_from("203.0.113.50")
    for i in range(10):
        resp = await untrusted.post(
            "/api/v1/device/code",
            headers={"X-Forwarded-For": f"192.0.2.{i + 1}"},
        )
        assert resp.status_code == 200

    blocked = await untrusted.post(
        "/api/v1/device/code",
        headers={"X-Forwarded-For": "192.0.2.99"},
    )
    assert blocked.status_code == 429

    # Now trust the proxy peer; distinct XFF IPs get separate buckets.
    app_instance.state.settings = replace(
        app_instance.state.settings,
        trusted_proxies=(ip_network("10.0.0.0/8"),),
    )
    proxy = client_from("10.0.0.5")
    for _ in range(10):
        assert (
            await proxy.post("/api/v1/device/code", headers={"X-Forwarded-For": "198.51.100.1"})
        ).status_code == 200
    assert (
        await proxy.post("/api/v1/device/code", headers={"X-Forwarded-For": "198.51.100.1"})
    ).status_code == 429
    assert (
        await proxy.post("/api/v1/device/code", headers={"X-Forwarded-For": "198.51.100.2"})
    ).status_code == 200


@pytest.mark.asyncio
async def test_e5_pair_failed_blocks_even_valid_code(
    app_instance, client, fake_clock: FakeClock
) -> None:
    set_auth_user(app_instance, "alice")
    valid_code = (await client.post("/api/v1/device/code")).json()["user_code"]

    for _ in range(5):
        resp = await client.post("/api/v1/pair", json={"user_code": "ZZZZ-ZZZZ"})
        assert resp.status_code == 404

    blocked = await client.post("/api/v1/pair", json={"user_code": valid_code})
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "rate_limited"
    assert int(blocked.headers["Retry-After"]) >= 1

    fake_clock.advance(60)
    ok = await client.post("/api/v1/pair", json={"user_code": valid_code})
    assert ok.status_code == 200


@pytest.mark.asyncio
async def test_e6_pair_successes_do_not_count(
    app_instance, client, fake_clock: FakeClock
) -> None:
    set_auth_user(app_instance, "alice")
    for _ in range(6):
        code = (await client.post("/api/v1/device/code")).json()["user_code"]
        resp = await client.post("/api/v1/pair", json={"user_code": code})
        assert resp.status_code == 200


@pytest.mark.asyncio
async def test_e7_pair_user_isolation(app_instance, client, fake_clock: FakeClock) -> None:
    set_auth_user(app_instance, "alice")
    for _ in range(5):
        assert (await client.post("/api/v1/pair", json={"user_code": "ZZZZ-ZZZZ"})).status_code == 404
    assert (await client.post("/api/v1/pair", json={"user_code": "ZZZZ-ZZZZ"})).status_code == 429

    set_auth_user(app_instance, "bob")
    bob_code = (await client.post("/api/v1/device/code")).json()["user_code"]
    assert (await client.post("/api/v1/pair", json={"user_code": bob_code})).status_code == 200


@pytest.mark.asyncio
async def test_e8_pair_global_attack_mode(
    app_instance, client, fake_clock: FakeClock
) -> None:
    app_instance.state.settings = replace(
        app_instance.state.settings,
        rl_pair_failed_global_per_min=3,
    )

    for handle in ("alice", "bob", "carol"):
        set_auth_user(app_instance, handle)
        assert (await client.post("/api/v1/pair", json={"user_code": "ZZZZ-ZZZZ"})).status_code == 404

    valid_a = (await client.post("/api/v1/device/code")).json()["user_code"]
    valid_d = (await client.post("/api/v1/device/code")).json()["user_code"]
    valid_a_after = (await client.post("/api/v1/device/code")).json()["user_code"]

    # (a) User A (has 1 failure) blocked even with valid code.
    set_auth_user(app_instance, "alice")
    blocked_a = await client.post("/api/v1/pair", json={"user_code": valid_a})
    assert blocked_a.status_code == 429
    assert int(blocked_a.headers["Retry-After"]) >= 1

    # (b) User D (no failures) pairs normally.
    set_auth_user(app_instance, "dave")
    assert (await client.post("/api/v1/pair", json={"user_code": valid_d})).status_code == 200

    # (c) User E (no failures) fails once -> 404, then next attempt -> 429.
    set_auth_user(app_instance, "eve")
    assert (await client.post("/api/v1/pair", json={"user_code": "ZZZZ-ZZZZ"})).status_code == 404
    assert (await client.post("/api/v1/pair", json={"user_code": "ZZZZ-ZZZZ"})).status_code == 429

    # (d) After advance(60), user A pairs successfully.
    fake_clock.advance(60)
    set_auth_user(app_instance, "alice")
    assert (await client.post("/api/v1/pair", json={"user_code": valid_a_after})).status_code == 200


@pytest.mark.asyncio
async def test_e9_work_polling_limit_and_last_seen_unchanged(
    app_instance, client, fake_clock: FakeClock
) -> None:
    dev_id, tok = await pair_device(client, "alice")
    headers = {"Authorization": f"Bearer {tok}"}

    for _ in range(6):
        resp = await client.get(f"/api/v1/devices/{dev_id}/work", headers=headers)
        assert resp.status_code == 204

    async with app_instance.state.session_maker() as db:
        seen_before = (
            await db.execute(select(Device.last_seen_at).where(Device.id == dev_id))
        ).scalar_one()

    fake_clock.advance(5)
    blocked = await client.get(f"/api/v1/devices/{dev_id}/work", headers=headers)
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "rate_limited"
    assert int(blocked.headers["Retry-After"]) >= 1

    async with app_instance.state.session_maker() as db:
        seen_after = (
            await db.execute(select(Device.last_seen_at).where(Device.id == dev_id))
        ).scalar_one()
    assert seen_after == seen_before

    fake_clock.advance(60)
    assert (await client.get(f"/api/v1/devices/{dev_id}/work", headers=headers)).status_code == 204


@pytest.mark.asyncio
async def test_e10_work_device_isolation_same_user(
    app_instance, client, fake_clock: FakeClock
) -> None:
    dev_a, tok_a = await pair_device(client, "alice")
    dev_b, tok_b = await pair_device(client, "alice")

    for _ in range(6):
        assert (
            await client.get(f"/api/v1/devices/{dev_a}/work", headers={"Authorization": f"Bearer {tok_a}"})
        ).status_code == 204
    assert (
        await client.get(f"/api/v1/devices/{dev_a}/work", headers={"Authorization": f"Bearer {tok_a}"})
    ).status_code == 429
    assert (
        await client.get(f"/api/v1/devices/{dev_b}/work", headers={"Authorization": f"Bearer {tok_b}"})
    ).status_code == 204


@pytest.mark.asyncio
async def test_e11_work_invalid_token_returns_401_and_no_budget_used(
    app_instance, client, fake_clock: FakeClock
) -> None:
    dev_id, tok = await pair_device(client, "alice")
    for _ in range(10):
        resp = await client.get(
            f"/api/v1/devices/{dev_id}/work",
            headers={"Authorization": "Bearer wrong-token"},
        )
        assert resp.status_code == 401

    for _ in range(6):
        assert (
            await client.get(f"/api/v1/devices/{dev_id}/work", headers={"Authorization": f"Bearer {tok}"})
        ).status_code == 204


@pytest.mark.asyncio
async def test_e12_block_logs_hashed_key_no_raw_identifiers(
    client_from, fake_clock: FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    raw_ip = "198.51.100.77"
    ac = client_from(raw_ip)
    for _ in range(10):
        assert (await ac.post("/api/v1/device/code")).status_code == 200

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="app.ratelimit"):
        blocked = await ac.post("/api/v1/device/code")
    assert blocked.status_code == 429

    warnings = [rec.getMessage() for rec in caplog.records if rec.levelno == logging.WARNING]
    assert len(warnings) == 1
    msg = warnings[0]
    assert "rule=device_code" in msg
    assert re.search(r"\bkey=[0-9a-f]{12}\b", msg)
    assert raw_ip not in msg
