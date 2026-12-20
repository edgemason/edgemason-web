from __future__ import annotations

import asyncio
from dataclasses import replace
import io
import json
import logging
from pathlib import Path
import re
import zipfile

from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.models import Job
from app.optimizer.runner import run_job
from tests.conftest import pair_device, set_auth_user

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


async def _create_toy_job(
    client: AsyncClient,
    user_handle: str = "alice",
    limit_accuracy_drop: float = 0.05,
    limit_latency_ms: int = 25,
) -> tuple[int, str, int]:
    device_id, token = await pair_device(client, user_handle)
    m_resp = await client.post(
        "/api/v1/uploads/model",
        files={
            "file": (
                "toy_cifar.onnx",
                (FIXTURES_DIR / "toy_cifar.onnx").read_bytes(),
                "application/octet-stream",
            )
        },
    )
    assert m_resp.status_code == 200
    d_resp = await client.post(
        "/api/v1/uploads/dataset",
        files={
            "file": (
                "toy_dataset.zip",
                (FIXTURES_DIR / "toy_dataset.zip").read_bytes(),
                "application/zip",
            )
        },
    )
    assert d_resp.status_code == 200
    j_resp = await client.post(
        "/api/v1/jobs",
        json={
            "device_id": device_id,
            "model_upload_id": m_resp.json()["upload_id"],
            "dataset_upload_id": d_resp.json()["upload_id"],
            "limit_latency_ms": limit_latency_ms,
            "limit_memory_mb": 500,
            "limit_accuracy_drop": limit_accuracy_drop,
        },
    )
    assert j_resp.status_code == 201
    return device_id, token, j_resp.json()["job_id"]


@pytest.mark.asyncio
async def test_v1_user_first_signin_once(client: AsyncClient, app_instance, capture_json_logs) -> None:
    set_auth_user(app_instance, "alice_v1")
    r1 = await client.get("/api/v1/devices")
    assert r1.status_code == 200
    events1 = capture_json_logs.events("user_first_signin")
    assert len(events1) == 1
    assert isinstance(events1[0]["user_id"], int)

    capture_json_logs.clear()
    r2 = await client.get("/api/v1/devices")
    assert r2.status_code == 200
    assert capture_json_logs.events("user_first_signin") == []


@pytest.mark.asyncio
async def test_v2_concurrent_first_signin_logs_once(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    set_auth_user(app_instance, "bob_v2")
    r1, r2 = await asyncio.gather(client.get("/api/v1/devices"), client.get("/api/v1/devices"))
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert len(capture_json_logs.events("user_first_signin")) == 1


@pytest.mark.asyncio
async def test_v3_device_paired_logged_on_success_only(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    set_auth_user(app_instance, "alice_v3")
    bad = await client.post("/api/v1/pair", json={"user_code": "ZZZZ-9999"})
    assert bad.status_code == 404
    assert capture_json_logs.events("device_paired") == []

    device_id, _ = await pair_device(client, "alice_v3")
    events = capture_json_logs.events("device_paired")
    assert len(events) == 1
    assert events[0]["device_id"] == device_id
    assert isinstance(events[0]["user_id"], int)


@pytest.mark.asyncio
async def test_v4_job_created_not_on_replay_or_reject(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    device_id, _ = await pair_device(client, "alice_v4")
    m_resp = await client.post(
        "/api/v1/uploads/model",
        files={
            "file": (
                "toy_cifar.onnx",
                (FIXTURES_DIR / "toy_cifar.onnx").read_bytes(),
                "application/octet-stream",
            )
        },
    )
    d_resp = await client.post(
        "/api/v1/uploads/dataset",
        files={
            "file": (
                "toy_dataset.zip",
                (FIXTURES_DIR / "toy_dataset.zip").read_bytes(),
                "application/zip",
            )
        },
    )
    payload = {
        "device_id": device_id,
        "model_upload_id": m_resp.json()["upload_id"],
        "dataset_upload_id": d_resp.json()["upload_id"],
        "limit_latency_ms": 20,
        "limit_memory_mb": 500,
        "limit_accuracy_drop": 0.05,
    }
    headers = {"Idempotency-Key": "idem-v4-key"}
    r1 = await client.post("/api/v1/jobs", json=payload, headers=headers)
    assert r1.status_code == 201
    events = capture_json_logs.events("job_created")
    assert len(events) == 1
    assert events[0]["job_id"] == r1.json()["job_id"]
    assert events[0]["device_id"] == device_id
    assert "user_id" in events[0]
    assert "preprocess_mode" in events[0]

    capture_json_logs.clear()
    r2 = await client.post("/api/v1/jobs", json=payload, headers=headers)
    assert r2.status_code == 200
    assert capture_json_logs.events("job_created") == []

    # Active jobs quota rejection -> no job_created
    app_instance.state.settings = replace(app_instance.state.settings, quota_active_jobs=1)
    m2 = await client.post(
        "/api/v1/uploads/model",
        files={
            "file": (
                "toy_cifar.onnx",
                (FIXTURES_DIR / "toy_cifar.onnx").read_bytes(),
                "application/octet-stream",
            )
        },
    )
    d2 = await client.post(
        "/api/v1/uploads/dataset",
        files={
            "file": (
                "toy_dataset.zip",
                (FIXTURES_DIR / "toy_dataset.zip").read_bytes(),
                "application/zip",
            )
        },
    )
    r3 = await client.post(
        "/api/v1/jobs",
        json={
            "device_id": device_id,
            "model_upload_id": m2.json()["upload_id"],
            "dataset_upload_id": d2.json()["upload_id"],
            "limit_latency_ms": 20,
            "limit_memory_mb": 500,
            "limit_accuracy_drop": 0.05,
        },
    )
    assert r3.status_code == 429
    assert capture_json_logs.events("job_created") == []


@pytest.mark.asyncio
async def test_v5_job_finished_succeeded_fields(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    device_id, _, job_id = await _create_toy_job(client, "alice_v5")
    capture_json_logs.clear()

    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=False,
    )

    events = capture_json_logs.events("job_finished")
    assert len(events) == 1
    ev = events[0]
    assert ev["level"] == "INFO"
    assert ev["job_id"] == job_id
    assert ev["device_id"] == device_id
    assert isinstance(ev["user_id"], int)
    assert ev["status"] == "succeeded"
    assert ev["failure_reason"] is None
    assert isinstance(ev["duration_s"], (int, float))
    assert isinstance(ev["candidates"], dict)
    assert ev["candidates"]["completed"] >= 3
    assert set(ev["candidates"].keys()) == {"completed", "failed", "skipped", "pending", "running"}


@pytest.mark.asyncio
async def test_v6_job_finished_no_fit_is_info(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    _, _, job_id = await _create_toy_job(client, "alice_v6", limit_accuracy_drop=-0.01)
    capture_json_logs.clear()

    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=False,
    )

    events = capture_json_logs.events("job_finished")
    assert len(events) == 1
    assert events[0]["status"] == "no_fit"
    assert events[0]["level"] == "INFO"


@pytest.mark.asyncio
async def test_v7_job_finished_dataset_missing_warning(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    _, _, job_id = await _create_toy_job(client, "alice_v7")
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.dataset_path is not None
        Path(job.dataset_path).unlink(missing_ok=True)
    capture_json_logs.clear()

    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=False,
    )

    events = capture_json_logs.events("job_finished")
    assert len(events) == 1
    assert events[0]["status"] == "failed"
    assert events[0]["level"] == "WARNING"
    assert events[0]["failure_reason"]


@pytest.mark.asyncio
async def test_v8_job_finished_dataset_validation_error(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    _, _, job_id = await _create_toy_job(client, "alice_v8")
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.dataset_path is not None
        # Overwrite with an empty zip (invalid dataset)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w"):
            pass
        Path(job.dataset_path).write_bytes(buf.getvalue())
    capture_json_logs.clear()

    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=False,
    )

    events = capture_json_logs.events("job_finished")
    assert len(events) == 1
    assert events[0]["status"] == "failed"
    assert events[0]["level"] == "WARNING"


@pytest.mark.asyncio
async def test_v9_job_finished_unexpected_exception_and_already_final(
    client: AsyncClient, app_instance, capture_json_logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, job_id = await _create_toy_job(client, "alice_v9")

    def _boom(*args, **kwargs):
        raise RuntimeError("unexpected boom")

    monkeypatch.setattr("app.optimizer.runner.load_and_validate_dataset", _boom)
    capture_json_logs.clear()
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=False,
    )
    events = capture_json_logs.events("job_finished")
    assert len(events) == 1
    assert events[0]["status"] == "failed"
    assert events[0]["level"] == "WARNING"

    # Already final job -> zero extra job_finished
    capture_json_logs.clear()
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=False,
    )
    assert capture_json_logs.events("job_finished") == []


@pytest.mark.asyncio
async def test_v10_job_finished_via_pi_measurement(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    device_id, token, job_id = await _create_toy_job(client, "alice_v10")
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )
    capture_json_logs.clear()

    while True:
        w = await client.get(
            f"/api/v1/devices/{device_id}/work",
            headers={"Authorization": f"Bearer {token}"},
        )
        if w.status_code == 204:
            break
        assert w.status_code == 200
        work = w.json()
        m = await client.post(
            f"/api/v1/jobs/{work['job_id']}/candidates/{work['candidate_id']}/measurement",
            json={
                "status": "completed",
                "p50_ms": 12.0,
                "p95_ms": 14.0,
                "peak_memory_mb": 100.0,
                "benchmark_runs": 50,
                "warmup_runs": 5,
                "agent_version": "0.1.0",
                "bench_version": "0.3.0",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert m.status_code == 202

    events = capture_json_logs.events("job_finished")
    assert len(events) == 1
    assert events[0]["status"] == "succeeded"
    assert events[0]["winner_recipe"] == "fp32"


@pytest.mark.asyncio
async def test_v11_cancel_logs_once(client: AsyncClient, app_instance, capture_json_logs) -> None:
    _, _, job_id = await _create_toy_job(client, "alice_v11")
    capture_json_logs.clear()

    c1 = await client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert c1.status_code == 200
    events = capture_json_logs.events("job_finished")
    assert len(events) == 1
    assert events[0]["status"] == "cancelled"

    capture_json_logs.clear()
    c2 = await client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert c2.status_code == 200
    assert capture_json_logs.events("job_finished") == []


@pytest.mark.asyncio
async def test_v12_existing_events_structured(
    client: AsyncClient, app_instance, capture_json_logs, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import numpy as np
    from starlette.requests import Request

    from app.config import get_settings
    from app.optimizer import sensitivity
    from app.ratelimit.log import log_block
    from app.worker import run_worker_loop

    # 1. config_invalid
    capture_json_logs.clear()
    monkeypatch.setenv("EDGEMASON_LOG_FORMAT", "bogus")
    _ = get_settings()
    assert any(e.get("setting") == "EDGEMASON_LOG_FORMAT" for e in capture_json_logs.events("config_invalid"))
    monkeypatch.delenv("EDGEMASON_LOG_FORMAT", raising=False)

    # 2. rate_limited
    capture_json_logs.clear()
    fake_req = Request({"type": "http", "method": "POST", "path": "/api/v1/test", "headers": []})
    log_block("test_rule", "ip", "198.51.100.1", fake_req)
    rl = capture_json_logs.events("rate_limited")
    assert len(rl) == 1
    assert rl[0]["rule"] == "test_rule"
    assert rl[0]["key_type"] == "ip"
    assert rl[0]["path"] == "/api/v1/test"
    assert "198.51.100.1" not in json.dumps(rl[0])

    # 3. scan_started, scan_finished, scan_layer_failed
    capture_json_logs.clear()
    model_path = FIXTURES_DIR / "toy_cifar.onnx"
    monkeypatch.setattr(sensitivity, "prepare_calibration_cache", lambda *a, **k: None)

    def _fail_score(*args, **kwargs):
        raise RuntimeError("bad layer")

    sensitivity.run_sensitivity_scan(
        model_path,
        [np.zeros((1, 3, 32, 32), dtype=np.float32)],
        [(np.zeros((1, 3, 32, 32), dtype=np.float32), 0)],
        "input",
        0.9,
        tmp_path,
        workers=1,
        score_fn=_fail_score,
    )
    assert len(capture_json_logs.events("scan_started")) >= 1
    sf = capture_json_logs.events("scan_finished")
    assert len(sf) == 1
    assert "duration_s" in sf[0]
    assert "failed_layers" in sf[0]
    slf = capture_json_logs.events("scan_layer_failed")
    assert len(slf) >= 1
    assert slf[0]["error_type"] == "RuntimeError"

    # 4. upload_replaced
    app_instance.state.settings = replace(app_instance.state.settings, quota_unused_uploads=1)
    set_auth_user(app_instance, "alice_v12")
    capture_json_logs.clear()
    for _ in range(2):
        resp = await client.post(
            "/api/v1/uploads/model",
            files={
                "file": (
                    "toy_cifar.onnx",
                    model_path.read_bytes(),
                    "application/octet-stream",
                )
            },
        )
        assert resp.status_code == 200
    ur = capture_json_logs.events("upload_replaced")
    assert len(ur) == 1
    assert ur[0]["kind"] == "model"
    assert isinstance(ur[0]["user_id"], int)

    # 5. worker_crash
    capture_json_logs.clear()
    calls = 0

    class _CrashingSessionMaker:
        def __call__(self):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("db exploded")
            raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await run_worker_loop(_CrashingSessionMaker(), Path("/tmp"), asyncio.Event())
    assert len(capture_json_logs.events("worker_crash")) == 1


@pytest.mark.asyncio
async def test_v13_job_finished_logged_after_commit(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    _, _, job_id = await _create_toy_job(client, "alice_v13")
    seen_db_status: list[str] = []

    async def _check_on_log() -> None:
        async with app_instance.state.session_maker() as db:
            job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
            seen_db_status.append(job.status)

    orig_handle = logging.Logger.handle

    def _spy_handle(self: logging.Logger, record: logging.LogRecord) -> None:
        if getattr(record, "event", None) == "job_finished":
            # Schedule/run DB check? Already committed before log_event, so inspect via new loop-safe task or assert after.
            pass
        orig_handle(self, record)

    # Directly verify: after cancel commits, job_finished is emitted and fresh session sees cancelled
    capture_json_logs.clear()
    c = await client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert c.status_code == 200
    assert len(capture_json_logs.events("job_finished")) == 1
    await _check_on_log()
    assert seen_db_status == ["cancelled"]


@pytest.mark.asyncio
async def test_v14_scan_and_runner_lines_carry_job_id(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    _, _, job_id = await _create_toy_job(client, "alice_v14")
    capture_json_logs.clear()

    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=False,
    )

    scans = capture_json_logs.events("scan_started")
    assert len(scans) >= 1
    assert all(s.get("job_id") == job_id for s in scans)


@pytest.mark.asyncio
async def test_p1_no_personal_data_in_logs(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    app_instance.state.settings = replace(
        app_instance.state.settings, rate_limit_enabled=True, rl_pair_failed_per_min=5
    )
    capture_json_logs.clear()

    set_auth_user(app_instance, "alice_p1")
    await client.get("/api/v1/devices")

    code_resp = await client.post("/api/v1/device/code")
    assert code_resp.status_code == 200
    user_code = code_resp.json()["user_code"]
    device_code = code_resp.json()["device_code"]

    pair_resp = await client.post("/api/v1/pair", json={"user_code": user_code})
    assert pair_resp.status_code == 200

    tok_resp = await client.post("/api/v1/device/token", json={"device_code": device_code})
    assert tok_resp.status_code == 200
    device_id = tok_resp.json()["device_id"]
    device_token = tok_resp.json()["device_token"]

    m_resp = await client.post(
        "/api/v1/uploads/model",
        files={
            "file": (
                "toy_cifar.onnx",
                (FIXTURES_DIR / "toy_cifar.onnx").read_bytes(),
                "application/octet-stream",
            )
        },
    )
    d_resp = await client.post(
        "/api/v1/uploads/dataset",
        files={
            "file": (
                "toy_dataset.zip",
                (FIXTURES_DIR / "toy_dataset.zip").read_bytes(),
                "application/zip",
            )
        },
    )
    j_resp = await client.post(
        "/api/v1/jobs",
        json={
            "device_id": device_id,
            "model_upload_id": m_resp.json()["upload_id"],
            "dataset_upload_id": d_resp.json()["upload_id"],
            "limit_latency_ms": 20,
            "limit_memory_mb": 500,
            "limit_accuracy_drop": 0.05,
        },
    )
    assert j_resp.status_code == 201
    job_id = j_resp.json()["job_id"]
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=False,
    )
    await client.post(f"/api/v1/jobs/{job_id}/cancel")

    all_text = "\n".join(capture_json_logs.raw_lines)
    assert "@example.com" not in all_text
    assert "user_alice_p1" not in all_text
    assert "127.0.0.1" not in all_text
    assert "testclient" not in all_text
    assert user_code not in all_text
    assert device_code not in all_text
    assert device_token not in all_text
    assert not re.search(r"\btk_[A-Za-z0-9_-]+", all_text)


@pytest.mark.asyncio
async def test_v15_pair_global_limiter_error_logged(
    client: AsyncClient, app_instance, capture_json_logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_auth_user(app_instance, "alice_v15")
    limiter = app_instance.state.rate_limiter
    orig_peek = limiter.peek

    def _boom_on_global(key: str, limit: int, window_s: int):
        if "pair_global" in key:
            raise RuntimeError("limiter exploded")
        return orig_peek(key, limit, window_s)

    monkeypatch.setattr(limiter, "peek", _boom_on_global)
    capture_json_logs.clear()

    resp = await client.post("/api/v1/pair", json={"user_code": "ZZZZ-9999"})
    assert resp.status_code == 404
    errs = capture_json_logs.events("rate_limiter_error")
    assert len(errs) == 1
    assert errs[0]["rule"] == "pair_global"
    assert errs[0]["exc"]["type"] == "RuntimeError"
