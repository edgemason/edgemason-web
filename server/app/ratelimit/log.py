import hashlib
import logging

from fastapi import Request

from app.logs import log_event

logger = logging.getLogger("app.ratelimit")


def _hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:12]


def log_block(rule: str, key_type: str, raw_key: str, request: Request) -> None:
    hashed = _hash_key(raw_key)
    log_event(
        logger,
        logging.WARNING,
        "rate_limited",
        f"Rate limited rule={rule} key_type={key_type} key={hashed} path={request.url.path}",
        rule=rule,
        key_type=key_type,
        key=hashed,
        path=request.url.path,
    )
