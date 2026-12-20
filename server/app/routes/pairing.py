from datetime import UTC, datetime, timedelta
import logging

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.db import get_db
from app.errors import ProblemError, rate_limited
from app.logs import log_event
from app.models import Device, DeviceCode
from app.ratelimit import check, client_ip, global_key, ip_key, record, user_key
from app.ratelimit.log import log_block
from app.security import (
    generate_device_code,
    generate_device_token,
    generate_user_code,
    hash_device_code,
    hash_device_token,
    normalize_user_code,
)

router = APIRouter(prefix="/api/v1", tags=["pairing"])
logger = logging.getLogger(__name__)

SLOW_DOWN_WINDOW_SECONDS = 2  # RFC 8628 polling contract


class DeviceTokenRequest(BaseModel):
    device_code: str


class PairRequest(BaseModel):
    user_code: str


@router.post("/device/code")
async def create_device_code(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    cfg = request.app.state.settings
    ip = client_ip(request, list(cfg.trusted_proxies))
    dec = check(
        request,
        "device_code",
        "ip",
        ip,
        ip_key("device_code", ip),
        cfg.rl_device_code_per_hour,
        3600,
    )
    if not dec.allowed:
        raise rate_limited(
            "rate_limited",
            f"Too many device code requests; try again in {dec.retry_after}s",
            dec.retry_after,
        )

    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=cfg.pair_code_ttl_s)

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

    base_url = cfg.web_base_url
    return {
        "user_code": user_code,
        "device_code": raw_device_code,
        "verification_uri": f"{base_url}/pair",
        "interval": cfg.pair_poll_interval_s,
        "expires_in": cfg.pair_code_ttl_s,
    }


@router.post("/device/token")
async def exchange_device_token(
    request: Request,
    body: DeviceTokenRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    cfg = request.app.state.settings
    ip = client_ip(request, list(cfg.trusted_proxies))
    dec = check(
        request,
        "device_token",
        "ip",
        ip,
        ip_key("device_token", ip),
        cfg.rl_device_token_per_min,
        60,
    )
    if not dec.allowed:
        raise ProblemError(
            400,
            "slow_down",
            "Polling too frequently",
            headers={"Retry-After": str(dec.retry_after)},
        )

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
    log_event(
        logger,
        logging.INFO,
        "device_paired",
        "Device paired",
        user_id=device.owner_id,
        device_id=device.id,
    )

    return {
        "device_token": raw_token,
        "device_id": device.id,
        "token_type": "Bearer",
    }


@router.post("/pair")
async def pair_device(
    request: Request,
    body: PairRequest,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> dict:
    cfg = request.app.state.settings
    u_key = user_key("pair_failed", user.id)
    g_key = global_key("pair_global")

    u_dec = check(
        request,
        "pair_failed",
        "user",
        str(user.id),
        u_key,
        cfg.rl_pair_failed_per_min,
        60,
        count=False,
    )
    if not u_dec.allowed:
        raise rate_limited(
            "rate_limited",
            f"Too many failed pairing attempts; try again in {u_dec.retry_after}s",
            u_dec.retry_after,
        )

    # Residual risk: while the global cap is tripped, each brand-new account with
    # no failures still gets one guess before it is blocked. That is bounded by
    # Clerk account creation rate, and one guess against ~1.1e12 codes is negligible.
    if cfg.rate_limit_enabled:
        limiter = getattr(request.app.state, "rate_limiter", None)
        if limiter is not None:
            try:
                g_dec = limiter.peek(g_key, cfg.rl_pair_failed_global_per_min, 60)
                if not g_dec.allowed:
                    has_failure = not limiter.peek(u_key, 1, 60).allowed
                    if has_failure:
                        log_block("pair_global", "global", "pair_global", request)
                        raise rate_limited(
                            "rate_limited",
                            f"Pairing is temporarily restricted after failed attempts; try again in {g_dec.retry_after}s",
                            g_dec.retry_after,
                        )
            except ProblemError:
                raise
            except Exception:
                logging.getLogger("app.ratelimit").exception(
                    "Rate limiter error rule=%s",
                    "pair_global",
                    extra={"event": "rate_limiter_error", "fields": {"rule": "pair_global"}},
                )

    now = datetime.now(UTC)
    normalized = normalize_user_code(body.user_code)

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
        record(request, "pair_failed", u_key, 60)
        record(request, "pair_global", g_key, 60)
        raise ProblemError(404, "code_not_found_or_expired", "Pairing code not found or expired")

    code_row.status = "approved"
    code_row.owner_id = user.id
    await db.commit()

    return {"paired": True}
