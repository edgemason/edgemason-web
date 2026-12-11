from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
import pytest
from sqlalchemy import update

from app.models import DeviceCode
from app.security import hash_device_code
from tests.conftest import pair_device, set_auth_user


@pytest.mark.asyncio
async def test_pairing_happy_path(client: AsyncClient, app_instance) -> None:
    code_resp = await client.post("/api/v1/device/code")
    assert code_resp.status_code == 200
    data = code_resp.json()
    assert len(data["device_code"]) >= 32
    assert data["interval"] == 5
    assert data["expires_in"] == 600
    assert data["verification_uri"] == "http://testserver/pair"

    pending_resp = await client.post(
        "/api/v1/device/token",
        json={"device_code": data["device_code"]},
    )
    assert pending_resp.status_code == 400
    assert pending_resp.headers["content-type"].startswith("application/problem+json")
    assert pending_resp.json()["error"] == "authorization_pending"

    set_auth_user(app_instance, "priya")
    pair_resp = await client.post(
        "/api/v1/pair",
        json={"user_code": data["user_code"].lower().replace("-", "")},
    )
    assert pair_resp.status_code == 200
    assert pair_resp.json() == {"paired": True}

    tok_resp = await client.post(
        "/api/v1/device/token",
        json={"device_code": data["device_code"]},
    )
    assert tok_resp.status_code == 200
    tok = tok_resp.json()
    assert tok["token_type"] == "Bearer"
    assert tok["device_token"].startswith("tk_")
    assert len(tok["device_token"]) >= 32
    assert isinstance(tok["device_id"], int)


@pytest.mark.asyncio
async def test_pairing_expired(client: AsyncClient, app_instance) -> None:
    code_resp = await client.post("/api/v1/device/code")
    data = code_resp.json()
    hashed = hash_device_code(data["device_code"])

    async with app_instance.state.session_maker() as session:
        await session.execute(
            update(DeviceCode)
            .where(DeviceCode.device_code == hashed)
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=10))
        )
        await session.commit()

    set_auth_user(app_instance, "priya")
    pair_resp = await client.post(
        "/api/v1/pair",
        json={"user_code": data["user_code"]},
    )
    assert pair_resp.status_code == 404
    assert pair_resp.json()["error"] == "code_not_found_or_expired"

    tok_resp = await client.post(
        "/api/v1/device/token",
        json={"device_code": data["device_code"]},
    )
    assert tok_resp.status_code == 400
    assert tok_resp.json()["error"] == "expired_token"


@pytest.mark.asyncio
async def test_pairing_wrong_device_code(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/device/token",
        json={"device_code": "nonexistent-device-code-0000000000000000"},
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_grant"


@pytest.mark.asyncio
async def test_pairing_double_redeem(client: AsyncClient, app_instance) -> None:
    code_resp = await client.post("/api/v1/device/code")
    data = code_resp.json()

    set_auth_user(app_instance, "priya")
    await client.post(
        "/api/v1/pair",
        json={"user_code": data["user_code"]},
    )

    first = await client.post("/api/v1/device/token", json={"device_code": data["device_code"]})
    assert first.status_code == 200

    second = await client.post("/api/v1/device/token", json={"device_code": data["device_code"]})
    assert second.status_code == 400
    assert second.json()["error"] == "invalid_grant"


@pytest.mark.asyncio
async def test_pairing_requires_auth(client: AsyncClient, app_instance) -> None:
    set_auth_user(app_instance, None)
    code_resp = await client.post("/api/v1/device/code")
    data = code_resp.json()

    resp = await client.post("/api/v1/pair", json={"user_code": data["user_code"]})
    assert resp.status_code == 401
    assert resp.json()["detail"] == "not_signed_in"


@pytest.mark.asyncio
async def test_pairing_slow_down(client: AsyncClient) -> None:
    code_resp = await client.post("/api/v1/device/code")
    data = code_resp.json()

    first = await client.post("/api/v1/device/token", json={"device_code": data["device_code"]})
    assert first.status_code == 400
    assert first.json()["error"] == "authorization_pending"

    second = await client.post("/api/v1/device/token", json={"device_code": data["device_code"]})
    assert second.status_code == 400
    assert second.json()["error"] == "slow_down"


@pytest.mark.asyncio
async def test_upload_bad_token(client: AsyncClient, fixture_report: dict) -> None:
    device_id, _ = await pair_device(client, "alice")

    resp = await client.post(
        f"/api/v1/devices/{device_id}/reports",
        json=fixture_report,
        headers={"Authorization": "Bearer tk_wrong_token"},
    )
    assert resp.status_code == 401
    assert resp.json()["error"] == "invalid_token"

    # Valid token used for a different device_id -> 401 (not 403)
    _, other_token = await pair_device(client, "bob")
    mismatch = await client.post(
        f"/api/v1/devices/{device_id}/reports",
        json=fixture_report,
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert mismatch.status_code == 401
    assert mismatch.json()["error"] == "invalid_token"


@pytest.mark.asyncio
async def test_upload_too_large(client: AsyncClient) -> None:
    device_id, token = await pair_device(client, "alice")
    oversized = b'{"pad":"' + (b"x" * 70000) + b'"}'

    resp = await client.post(
        f"/api/v1/devices/{device_id}/reports",
        content=oversized,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    assert resp.status_code == 413
