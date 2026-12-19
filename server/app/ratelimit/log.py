import hashlib
import logging

from fastapi import Request

from app.errors import get_request_id

logger = logging.getLogger("app.ratelimit")


def _hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:12]


def log_block(rule: str, key_type: str, raw_key: str, request: Request) -> None:
    logger.warning(
        "rate_limited rule=%s key_type=%s key=%s path=%s request_id=%s",
        rule,
        key_type,
        _hash_key(raw_key),
        request.url.path,
        get_request_id(request),
    )
