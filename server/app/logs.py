from __future__ import annotations

from contextvars import ContextVar
from datetime import UTC, datetime
import json
import logging
import sys
import traceback
from typing import Any

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
job_id_var: ContextVar[int | None] = ContextVar("job_id", default=None)

_ALWAYS_RESERVED = frozenset({"ts", "level", "logger", "event", "msg", "exc"})


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    message: str,
    /,
    **fields: Any,
) -> None:
    logger.log(level, message, extra={"event": event, "fields": fields})


def _utc_iso_ms(ts: float) -> str:
    dt = datetime.fromtimestamp(ts, tz=UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = _utc_iso_ms(record.created)
        try:
            payload: dict[str, Any] = {
                "ts": ts,
                "level": record.levelname,
                "logger": record.name,
                "event": getattr(record, "event", None) or "log",
                "msg": record.getMessage(),
            }
            req_id = request_id_var.get()
            if req_id is not None:
                payload["request_id"] = req_id
            j_id = job_id_var.get()
            if j_id is not None:
                payload["job_id"] = j_id

            fields = getattr(record, "fields", None)
            if isinstance(fields, dict):
                for k, v in fields.items():
                    if k in ("request_id", "job_id") and k in payload and payload[k] == v:
                        continue
                    key = f"field_{k}" if (k in _ALWAYS_RESERVED or k in payload) else k
                    payload[key] = v

            if record.exc_info and record.exc_info[0] is not None:
                exc_type, exc_val, exc_tb = record.exc_info
                payload["exc"] = {
                    "type": exc_type.__name__,
                    "message": str(exc_val),
                    "traceback": "".join(traceback.format_exception(exc_type, exc_val, exc_tb)),
                }

            return json.dumps(payload, default=str, ensure_ascii=False)
        except Exception:
            fallback = {
                "ts": ts,
                "level": record.levelname,
                "logger": record.name,
                "event": "log_format_error",
                "msg": repr(record.msg)[:500],
            }
            try:
                return json.dumps(fallback, default=str, ensure_ascii=False)
            except Exception:
                return f'{{"ts":"{ts}","level":"ERROR","logger":"app.logs","event":"log_format_error","msg":"unformattable"}}'


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        dt = datetime.fromtimestamp(record.created, tz=UTC)
        ts = dt.strftime("%Y-%m-%d %H:%M:%S.") + f"{dt.microsecond // 1000:03d}"
        event = getattr(record, "event", None) or "log"
        parts = [ts, record.levelname, record.name, event]

        req_id = request_id_var.get()
        if req_id is not None:
            parts.append(f"request_id={req_id}")
        j_id = job_id_var.get()
        if j_id is not None:
            parts.append(f"job_id={j_id}")

        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            for k, v in fields.items():
                parts.append(f"{k}={v}")

        line = " ".join(parts) + f" :: {record.getMessage()}"
        if record.exc_info and record.exc_info[0] is not None:
            tb = "".join(traceback.format_exception(*record.exc_info)).rstrip()
            line = f"{line}\n{tb}"
        return line


def setup_logging(settings: Any) -> None:
    fmt_name = getattr(settings, "log_format", "json")
    lvl_name = getattr(settings, "log_level", "INFO")
    level = getattr(logging, str(lvl_name).upper(), logging.INFO)

    formatter: logging.Formatter = (
        TextFormatter() if str(fmt_name).lower() == "text" else JsonFormatter()
    )

    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    root.addHandler(handler)
    root.setLevel(level)

    # At DEBUG these write out signed requests and links: the key ID and the signature.
    for name in ("botocore", "boto3", "s3transfer", "urllib3"):
        logging.getLogger(name).setLevel(max(level, logging.INFO))

    for name in ("uvicorn", "uvicorn.error"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers.clear()
        uv_logger.propagate = True

    uv_access = logging.getLogger("uvicorn.access")
    uv_access.handlers.clear()
    uv_access.propagate = False
    uv_access.disabled = True
