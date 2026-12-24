from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.models import Job, JobCandidate
from app.optimizer.runner import run_job
from tests.conftest import pair_device

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


async def _setup_toy_job(
    client: AsyncClient,
    user_handle: str = "alice_cr",
    *,
    limit_latency_ms: int = 25,
    limit_memory_mb: int = 500,
    limit_accuracy_drop: float = 0.05,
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
            "limit_memory_mb": limit_memory_mb,
            "limit_accuracy_drop": limit_accuracy_drop,
        },
    )
    assert j_resp.status_code == 201
    return device_id, token, j_resp.json()["job_id"]


@pytest.mark.asyncio
async def test_f1_step5_does_not_close_job_while_candidate_running_on_pi(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    device_id, token, job_id = await _setup_toy_job(client, "alice_f1", limit_latency_ms=50)

    # First build fp32 normally, mark remaining candidates failed/skipped, and make fp32 running on Pi
    # by hooking runner right before step 5.
    from app.optimizer import runner as runner_mod

    orig_build = runner_mod.build_candidate
    built_fp32 = False

    def _build_one_only(recipe, *args, **kwargs):
        nonlocal built_fp32
        if recipe == "fp32":
            built_fp32 = True
            return orig_build(recipe, *args, **kwargs)
        raise RuntimeError("skip others")

    monkeypatch.setattr(runner_mod, "build_candidate", _build_one_only)

    # Run through step 4; we'll intercept select_winner/step 5 by instead pre-marking fp32 as taken by Pi
    # after it's built, using a wrapper on runner_mod.gate_candidate.
    orig_gate = runner_mod.gate_candidate
    marked_pi_running = False

    def _gate_and_mark(recipe, *args, **kwargs):
        return orig_gate(recipe, *args, **kwargs)

    # Simpler: run_job with await_device=True once, or hook safe_unlink(cache_path) right before step 5!
    orig_unlink = runner_mod.safe_unlink

    def _hook_before_step5(path):
        nonlocal marked_pi_running
        orig_unlink(path)

    # Actually: set fp32 to running-on-Pi synchronously inside a quick helper? We are in async loop,
    # so we can hook an async function or run_job on a second pass after marking fp32 running!
    # Wait: let's use build_candidate to let fp32 build and others fail, then before step 5 runs,
    # let's pause at _is_cancelled on the last recipe.
    hit_last = asyncio.Event()
    proceed_last = asyncio.Event()
    orig_is_cancelled = runner_mod._is_cancelled

    async def _pause_on_last(sm, jid):
        res = await orig_is_cancelled(sm, jid)
        # On the last recipe in MENU, fp32 is already built & pending; mark it running on Pi.
        async with sm() as db:
            cands = (
                await db.execute(select(JobCandidate).where(JobCandidate.job_id == jid))
            ).scalars().all()
            fp32 = next((c for c in cands if c.recipe == "fp32"), None)
            if fp32 is not None and fp32.artifact_path is not None and not hit_last.is_set():
                fp32.status = "running"
                fp32.benchmark_started_at = datetime.now(UTC)
                await db.commit()
                hit_last.set()
        return res

    monkeypatch.setattr(runner_mod, "_is_cancelled", _pause_on_last)
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )
    assert built_fp32 and hit_last.is_set()

    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["status"] == "running"
    assert detail["winner_candidate_id"] is None

    # Now Pi uploads measurement for fp32 -> job finishes and picks fp32!
    fp32_id = next(c["id"] for c in detail["candidates"] if c["recipe"] == "fp32")
    m = await client.post(
        f"/api/v1/jobs/{job_id}/candidates/{fp32_id}/measurement",
        json={
            "status": "completed",
            "p50_ms": 10.0,
            "p95_ms": 12.0,
            "peak_memory_mb": 100.0,
            "benchmark_runs": 50,
            "warmup_runs": 5,
            "agent_version": "0.1.0",
            "bench_version": "0.3.0",
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert m.status_code == 202

    detail2 = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail2["status"] == "succeeded"
    assert detail2["winner_recipe"] == "fp32"


@pytest.mark.asyncio
async def test_f2_upload_and_step5_race_finishes_once(
    client: AsyncClient, app_instance, capture_json_logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, token, job_id = await _setup_toy_job(client, "alice_f2", limit_latency_ms=50)
    from app.optimizer import runner as runner_mod

    orig_build = runner_mod.build_candidate

    def _build_fp32_only(recipe, *args, **kwargs):
        if recipe == "fp32":
            return orig_build(recipe, *args, **kwargs)
        raise RuntimeError("skip others")

    monkeypatch.setattr(runner_mod, "build_candidate", _build_fp32_only)

    # Mark fp32 as running on Pi right before step 5, then race upload_measurement with step 5!
    step5_entered = asyncio.Event()
    allow_step5_finish = asyncio.Event()
    orig_is_cancelled = runner_mod._is_cancelled

    fp32_cid_holder: list[int] = []

    async def _hook_last(sm, jid):
        res = await orig_is_cancelled(sm, jid)
        async with sm() as db:
            cands = (
                await db.execute(select(JobCandidate).where(JobCandidate.job_id == jid))
            ).scalars().all()
            fp32 = next((c for c in cands if c.recipe == "fp32"), None)
            if fp32 is not None and fp32.artifact_path is not None and not fp32_cid_holder:
                fp32.status = "running"
                fp32.benchmark_started_at = datetime.now(UTC)
                await db.commit()
                fp32_cid_holder.append(fp32.id)
                step5_entered.set()
                await allow_step5_finish.wait()
        return res

    monkeypatch.setattr(runner_mod, "_is_cancelled", _hook_last)
    capture_json_logs.clear()

    runner_task = asyncio.create_task(
        run_job(
            job_id,
            app_instance.state.session_maker,
            app_instance.state.settings.artifact_dir,
            await_device=True,
        )
    )
    await step5_entered.wait()

    # Release step 5 and fire measurement concurrently
    allow_step5_finish.set()
    upload_task = asyncio.create_task(
        client.post(
            f"/api/v1/jobs/{job_id}/candidates/{fp32_cid_holder[0]}/measurement",
            json={
                "status": "completed",
                "p50_ms": 11.0,
                "p95_ms": 13.0,
                "peak_memory_mb": 100.0,
                "benchmark_runs": 50,
                "warmup_runs": 5,
                "agent_version": "0.1.0",
                "bench_version": "0.3.0",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
    )
    await asyncio.gather(runner_task, upload_task)

    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["status"] == "succeeded"
    assert detail["winner_recipe"] == "fp32"
    assert len(capture_json_logs.events("job_finished")) == 1


@pytest.mark.asyncio
async def test_f3_all_terminal_at_step5_finishes_at_once(
    client: AsyncClient, app_instance, capture_json_logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, job_id = await _setup_toy_job(client, "alice_f3")
    from app.optimizer import runner as runner_mod

    def _fail_all(recipe, *args, **kwargs):
        raise RuntimeError("cannot quantize")

    monkeypatch.setattr(runner_mod, "build_candidate", _fail_all)
    capture_json_logs.clear()

    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )

    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["status"] == "failed"
    assert len(capture_json_logs.events("job_finished")) == 1


@pytest.mark.asyncio
async def test_f4_cancel_racing_with_finalization_logs_once(
    client: AsyncClient, app_instance, capture_json_logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    device_id, token, job_id = await _setup_toy_job(client, "alice_f4")
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )

    # Fetch all candidates except the last, upload them, then race cancel with the last upload.
    taken: list[dict] = []
    while True:
        w = await client.get(
            f"/api/v1/devices/{device_id}/work",
            headers={"Authorization": f"Bearer {token}"},
        )
        if w.status_code == 204:
            break
        assert w.status_code == 200
        taken.append(w.json())

    for work in taken[:-1]:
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

    capture_json_logs.clear()
    last = taken[-1]
    c_resp, m_resp = await asyncio.gather(
        client.post(f"/api/v1/jobs/{job_id}/cancel"),
        client.post(
            f"/api/v1/jobs/{last['job_id']}/candidates/{last['candidate_id']}/measurement",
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
        ),
    )
    assert c_resp.status_code == 200
    assert m_resp.status_code == 202

    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["status"] in ("cancelled", "succeeded")
    finished = capture_json_logs.events("job_finished")
    assert len(finished) == 1
    assert finished[0]["status"] == detail["status"]
