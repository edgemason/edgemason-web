from __future__ import annotations

import logging

from fastapi import Request

from app.ratelimit.limiter import Decision
from app.ratelimit.log import log_block

logger = logging.getLogger("app.ratelimit")


def check(
    request: Request,
    rule: str,
    key_type: str,
    raw_key: str,
    key: str,
    limit: int,
    window_s: int,
    *,
    count: bool = True,
) -> Decision:
    settings = getattr(request.app.state, "settings", None)
    if settings is not None and not getattr(settings, "rate_limit_enabled", True):
        return Decision(allowed=True, retry_after=0)

    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        return Decision(allowed=True, retry_after=0)

    try:
        dec = limiter.hit(key, limit, window_s) if count else limiter.peek(key, limit, window_s)
    except Exception:
        logger.exception(
            "Rate limiter error rule=%s",
            rule,
            extra={"event": "rate_limiter_error", "fields": {"rule": rule}},
        )
        return Decision(allowed=True, retry_after=0)

    if not dec.allowed:
        log_block(rule, key_type, raw_key, request)
    return dec


def record(request: Request, rule: str, key: str, window_s: int) -> None:
    settings = getattr(request.app.state, "settings", None)
    if settings is not None and not getattr(settings, "rate_limit_enabled", True):
        return

    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        return

    try:
        limiter.add(key, window_s)
    except Exception:
        logger.exception(
            "Rate limiter error rule=%s",
            rule,
            extra={"event": "rate_limiter_error", "fields": {"rule": rule}},
        )
