from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.errors import ProblemError
from app.models import Device, DeviceCode, User
from app.security import (
    generate_device_code,
    generate_device_token,
    generate_user_code,
    hash_device_code,
    hash_device_token,
    normalize_user_code,
)

router = APIRouter(prefix="/api/v1", tags=["pairing"])

CODE_TTL_SECONDS = 600
POLL_INTERVAL_SECONDS = 5
SLOW_DOWN_WINDOW_SECONDS = 2


class DeviceTokenRequest(BaseModel):
    device_code: str


class PairRequest(BaseModel):
    user_code: str


def require_dev_user(request: Request) -> str:
    handle = request.headers.get("X-Dev-User", "").strip()
    if not handle:
        raise ProblemError(401, "no_dev_user", "X-Dev-User header is required")
    return handle


@router.post("/device/code")
async def create_device_code(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=CODE_TTL_SECONDS)

    user_code = generate_user_code()
    raw_device_code = generate_device_code()
    hashed_device_code = hash_device_code(raw_device_code)

    row = DeviceCode(
        user_code=user_code,
        device_code=hashed_device_code,
        status="pending",
        expires_at=expires_at,
    )
    db.add(row)
    await db.commit()

    base_url = request.app.state.settings.public_base_url
    return {
        "user_code": user_code,
        "device_code": raw_device_code,
        "verification_uri": f"{base_url}/pair",
        "interval": POLL_INTERVAL_SECONDS,
        "expires_in": CODE_TTL_SECONDS,
    }


@router.post("/device/token")
async def exchange_device_token(
    body: DeviceTokenRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    now = datetime.now(UTC)
    hashed = hash_device_code(body.device_code)

    stmt = select(DeviceCode).where(DeviceCode.device_code == hashed).with_for_update()
    row = (await db.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise ProblemError(400, "invalid_grant", "Unknown device_code")

    if row.status == "redeemed":
        raise ProblemError(400, "invalid_grant", "device_code has already been redeemed")

    if row.status == "expired" or row.expires_at <= now:
        if row.status != "expired":
            row.status = "expired"
            await db.commit()
        raise ProblemError(400, "expired_token", "device_code has expired")

    if row.status == "pending":
        too_fast = (
            row.last_polled_at is not None
            and (now - row.last_polled_at).total_seconds() < SLOW_DOWN_WINDOW_SECONDS
        )
        row.last_polled_at = now
        await db.commit()
        if too_fast:
            raise ProblemError(400, "slow_down", "Polling too frequently")
        raise ProblemError(400, "authorization_pending", "Waiting for user authorization")

    if row.status != "approved" or row.owner_id is None:
        raise ProblemError(400, "invalid_grant", "Invalid device_code state")

    raw_token = generate_device_token()
    device = Device(
        owner_id=row.owner_id,
        name="pending-device",
        device_token_hash=hash_device_token(raw_token),
    )
    db.add(device)
    row.status = "redeemed"
    await db.commit()
    await db.refresh(device)

    return {
        "device_token": raw_token,
        "device_id": device.id,
        "token_type": "Bearer",
    }


@router.post("/pair")
async def pair_device(
    body: PairRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    handle = require_dev_user(request)
    now = datetime.now(UTC)
    normalized = normalize_user_code(body.user_code)

    upsert_stmt = (
        pg_insert(User)
        .values(handle=handle)
        .on_conflict_do_update(index_elements=[User.handle], set_={"handle": handle})
        .returning(User.id)
    )
    owner_id = (await db.execute(upsert_stmt)).scalar_one()

    stmt = (
        select(DeviceCode)
        .where(
            DeviceCode.user_code == normalized,
            DeviceCode.status == "pending",
            DeviceCode.expires_at > now,
        )
        .with_for_update()
    )
    code_row = (await db.execute(stmt)).scalar_one_or_none()
    if code_row is None:
        await db.rollback()
        raise ProblemError(404, "code_not_found_or_expired", "Pairing code not found or expired")

    code_row.status = "approved"
    code_row.owner_id = owner_id
    await db.commit()

    return {"paired": True}
