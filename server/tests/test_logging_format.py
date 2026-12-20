from __future__ import annotations

from dataclasses import replace
import io
import json
import logging
from pathlib import Path
import re

import pytest


def _format_one(record_fn) -> tuple[str, dict]:
    from app.logs import JsonFormatter

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("test.format")
    logger.handlers.clear()
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    record_fn(logger)
    raw = stream.getvalue()
    lines = raw.splitlines()
    assert len(lines) == 1
    return lines[0], json.loads(lines[0])


def test_f1_plain_logger_info_json() -> None:
    _, data = _format_one(lambda log: log.info("hi"))
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", data["ts"])
    assert data["level"] == "INFO"
    assert data["logger"] == "test.format"
    assert data["event"] == "log"
    assert data["msg"] == "hi"
    assert "request_id" not in data
    assert "job_id" not in data


def test_f2_log_event_top_level_fields() -> None:
    from app.logs import log_event

    _, data = _format_one(lambda log: log_event(log, logging.INFO, "job_created", "Job created", job_id=7))
    assert data["event"] == "job_created"
    assert data["msg"] == "Job created"
    assert data["job_id"] == 7


def test_f3_unserializable_fields_become_strings() -> None:
    from app.logs import log_event

    class _Weird:
        def __str__(self) -> str:
            return "weird-obj"

    _, data = _format_one(
        lambda log: log_event(
            log,
            logging.INFO,
            "custom",
            "hi",
            obj=_Weird(),
            path=Path("/tmp/foo.onnx"),
            raw=b"abc",
        )
    )
    assert data["obj"] == "weird-obj"
    assert data["path"] == "/tmp/foo.onnx"
    assert "abc" in data["raw"]


def test_f4_exception_formatted_on_single_line() -> None:
    def _emit(log: logging.Logger) -> None:
        try:
            raise ValueError("bad input")
        except ValueError:
            log.exception("failed step")

    raw, data = _format_one(_emit)
    assert "\n" not in raw
    assert data["exc"]["type"] == "ValueError"
    assert data["exc"]["message"] == "bad input"
    assert "\n" in data["exc"]["traceback"]
    assert "ValueError: bad input" in data["exc"]["traceback"]


def test_f5_multiline_message_is_one_physical_line() -> None:
    raw, data = _format_one(lambda log: log.info("line1\nline2\nline3"))
    assert "\n" not in raw
    assert data["msg"] == "line1\nline2\nline3"


def test_f6_reserved_field_names_prefixed() -> None:
    from app.logs import log_event

    _, data = _format_one(
        lambda log: log_event(
            log,
            logging.INFO,
            "test_evt",
            "msg",
            level="FAKE",
            ts="1999",
            event="other",
            msg="override",
        )
    )
    assert data["level"] == "INFO"
    assert data["event"] == "test_evt"
    assert data["msg"] == "msg"
    assert data["ts"] != "1999"
    assert data["field_level"] == "FAKE"
    assert data["field_ts"] == "1999"
    assert data["field_event"] == "other"
    assert data["field_msg"] == "override"


def test_f7_formatter_failure_emits_log_format_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.logs import JsonFormatter

    real_dumps = json.dumps
    calls = 0

    def _flaky_dumps(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise TypeError("cannot serialize")
        return real_dumps(*args, **kwargs)

    monkeypatch.setattr("app.logs.json.dumps", _flaky_dumps)

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("test.f7")
    logger.handlers.clear()
    logger.propagate = False
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)

    logger.info("hello world")
    data = json.loads(stream.getvalue().strip())
    assert data["event"] == "log_format_error"
    assert "hello world" in data["msg"]


@pytest.mark.asyncio
async def test_f8_request_id_and_http_request_access_log(
    app_instance, client_from, capture_json_logs
) -> None:
    logging.getLogger("test.req").info("outside request")
    outside = capture_json_logs.records[-1]
    assert "request_id" not in outside

    capture_json_logs.clear()
    ac = client_from("198.51.100.42")
    resp = await ac.get("/api/v1/devices?foo=bar")
    assert resp.status_code == 200
    rid = resp.headers["X-Request-ID"]

    http_events = capture_json_logs.events("http_request")
    assert len(http_events) == 1
    ev = http_events[0]
    assert ev["request_id"] == rid
    assert ev["method"] == "GET"
    assert ev["path"] == "/api/v1/devices"
    assert ev["status"] == 200
    assert isinstance(ev["duration_ms"], (int, float))
    assert "198.51.100.42" not in json.dumps(ev)


def test_f9_setup_logging_idempotent_uvicorn_and_text_format(
    app_instance, monkeypatch: pytest.MonkeyPatch, capture_json_logs
) -> None:
    from app.config import get_settings
    from app.logs import JsonFormatter, TextFormatter, setup_logging

    cfg = replace(app_instance.state.settings, log_format="json", log_level="INFO")
    setup_logging(cfg)
    setup_logging(cfg)

    root = logging.getLogger()
    assert len(root.handlers) == 1
    assert isinstance(root.handlers[0].formatter, JsonFormatter)

    uv_err = logging.getLogger("uvicorn.error")
    assert uv_err.handlers == []
    assert uv_err.propagate is True

    uv_acc = logging.getLogger("uvicorn.access")
    assert uv_acc.handlers == []
    assert uv_acc.propagate is False
    assert uv_acc.disabled is True

    cfg_text = replace(cfg, log_format="text")
    setup_logging(cfg_text)
    assert isinstance(root.handlers[0].formatter, TextFormatter)

    capture_json_logs.clear()
    monkeypatch.setenv("EDGEMASON_LOG_LEVEL", "INVALID_LVL")
    bad_cfg = get_settings()
    assert bad_cfg.log_level == "INFO"
    assert any(
        e.get("setting") == "EDGEMASON_LOG_LEVEL" for e in capture_json_logs.events("config_invalid")
    )

    # Restore JSON formatter for other tests.
    setup_logging(cfg)


def test_f10_duplicate_context_id_not_duplicated_as_field() -> None:
    from app.logs import job_id_var, log_event, request_id_var

    t_req = request_id_var.set("req-123")
    t_job = job_id_var.set(42)
    try:
        _, same = _format_one(
            lambda log: log_event(
                log,
                logging.INFO,
                "job_finished",
                "done",
                request_id="req-123",
                job_id=42,
            )
        )
        assert same["request_id"] == "req-123"
        assert same["job_id"] == 42
        assert "field_request_id" not in same
        assert "field_job_id" not in same

        _, diff = _format_one(
            lambda log: log_event(
                log,
                logging.INFO,
                "job_finished",
                "done",
                request_id="other-req",
                job_id=99,
            )
        )
        assert diff["request_id"] == "req-123"
        assert diff["job_id"] == 42
        assert diff["field_request_id"] == "other-req"
        assert diff["field_job_id"] == 99
    finally:
        job_id_var.reset(t_job)
        request_id_var.reset(t_req)
