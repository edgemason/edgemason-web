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

    # Fetch & upload all candidates except the last one-by-one, then fetch the last and race cancel with it.
    detail0 = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    total_cands = len(detail0["candidates"])
    for _ in range(total_cands - 1):
        w = await client.get(
            f"/api/v1/devices/{device_id}/work",
            headers={"Authorization": f"Bearer {token}"},
        )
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

    w_last = await client.get(
        f"/api/v1/devices/{device_id}/work",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert w_last.status_code == 200
    last = w_last.json()

    capture_json_logs.clear()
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


@pytest.mark.asyncio
async def test_p1_dead_candidate_requeued_on_next_poll(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    device_id, token, job_id = await _setup_toy_job(client, "alice_p1")
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )

    w1 = await client.get(
        f"/api/v1/devices/{device_id}/work",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert w1.status_code == 200
    cid = w1.json()["candidate_id"]
    recipe = w1.json()["recipe"]

    async with app_instance.state.session_maker() as db:
        first_started = (
            await db.execute(select(JobCandidate.benchmark_started_at).where(JobCandidate.id == cid))
        ).scalar_one()

    capture_json_logs.clear()
    w2 = await client.get(
        f"/api/v1/devices/{device_id}/work",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert w2.status_code == 200
    assert w2.json()["candidate_id"] == cid

    async with app_instance.state.session_maker() as db:
        cand = (await db.execute(select(JobCandidate).where(JobCandidate.id == cid))).scalar_one()
        assert cand.retry_count == 1
        assert cand.benchmark_started_at is not None
        assert cand.benchmark_started_at >= first_started

    requeued = capture_json_logs.events("candidate_requeued")
    assert len(requeued) == 1
    assert requeued[0]["job_id"] == job_id
    assert requeued[0]["candidate_id"] == cid
    assert requeued[0]["device_id"] == device_id
    assert requeued[0]["recipe"] == recipe
    assert requeued[0]["retry_count"] == 1


@pytest.mark.asyncio
async def test_p2_fifth_poll_skips_candidate_after_3_retries(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    device_id, token, job_id = await _setup_toy_job(client, "alice_p2")
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )

    # Disable rate limit for rapid 5 polls
    from dataclasses import replace

    app_instance.state.settings = replace(app_instance.state.settings, rate_limit_enabled=False)

    w1 = await client.get(
        f"/api/v1/devices/{device_id}/work",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert w1.status_code == 200
    cid = w1.json()["candidate_id"]
    recipe = w1.json()["recipe"]

    # Polls 2, 3, 4: requeue (retry_count 1, 2, 3)
    for expected_retry in (1, 2, 3):
        w = await client.get(
            f"/api/v1/devices/{device_id}/work",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert w.status_code == 200
        assert w.json()["candidate_id"] == cid
        async with app_instance.state.session_maker() as db:
            cand = (await db.execute(select(JobCandidate).where(JobCandidate.id == cid))).scalar_one()
            assert cand.retry_count == expected_retry

    # Poll 5: dropped as skipped with device_stopped_responding, returns next candidate
    capture_json_logs.clear()
    w5 = await client.get(
        f"/api/v1/devices/{device_id}/work",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert w5.status_code == 200
    assert w5.json()["candidate_id"] != cid

    async with app_instance.state.session_maker() as db:
        cand = (await db.execute(select(JobCandidate).where(JobCandidate.id == cid))).scalar_one()
        assert cand.status == "skipped"
        assert cand.skip_reason == "device_stopped_responding"
        assert cand.retry_count == 3

    dropped = capture_json_logs.events("candidate_dropped")
    assert len(dropped) == 1
    assert dropped[0]["job_id"] == job_id
    assert dropped[0]["candidate_id"] == cid
    assert dropped[0]["device_id"] == device_id
    assert dropped[0]["recipe"] == recipe
    assert dropped[0]["retry_count"] == 3


@pytest.mark.asyncio
async def test_p3_dropped_last_candidate_finalizes_job_in_poll(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    from dataclasses import replace

    app_instance.state.settings = replace(app_instance.state.settings, rate_limit_enabled=False)

    # Case A: one completed, last one dies 4 times -> job succeeds on 5th poll
    device_id, token, job_id = await _setup_toy_job(client, "alice_p3a", limit_latency_ms=50)
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )
    async with app_instance.state.session_maker() as db:
        cands = (
            await db.execute(
                select(JobCandidate)
                .where(JobCandidate.job_id == job_id)
                .order_by(JobCandidate.id.asc())
            )
        ).scalars().all()
        cands[0].status = "completed"
        cands[0].latency_p50_ms = 10.0
        cands[0].memory_peak_mb = 100.0
        cands[0].finished_at = datetime.now(UTC)
        for c in cands[1:-1]:
            c.status = "skipped"
            c.finished_at = datetime.now(UTC)
        last_cid = cands[-1].id
        await db.commit()

    # Poll 1 takes last_cid; polls 2..4 retry; poll 5 drops it and finishes job!
    for _ in range(4):
        w = await client.get(
            f"/api/v1/devices/{device_id}/work",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert w.status_code == 200
        assert w.json()["candidate_id"] == last_cid

    capture_json_logs.clear()
    w5 = await client.get(
        f"/api/v1/devices/{device_id}/work",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert w5.status_code == 204
    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["status"] == "succeeded"
    assert detail["winner_candidate_id"] is not None
    finished = capture_json_logs.events("job_finished")
    assert len(finished) == 1
    assert finished[0]["status"] == "succeeded"

    # Case B: none completed, last one dies 4 times -> job fails on 5th poll
    _, _, job_id2 = await _setup_toy_job(client, "alice_p3a", limit_latency_ms=50)
    # Reuse same device (pair_device above created a second device; pair_device returns latest)
    # Actually _setup_toy_job paired a second device; let's just read device_id/token from _setup_toy_job
    device_id2, token2, job_id2 = await _setup_toy_job(client, "alice_p3b", limit_latency_ms=50)
    await run_job(
        job_id2,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )
    async with app_instance.state.session_maker() as db:
        cands2 = (
            await db.execute(
                select(JobCandidate)
                .where(JobCandidate.job_id == job_id2)
                .order_by(JobCandidate.id.asc())
            )
        ).scalars().all()
        for c in cands2[:-1]:
            c.status = "skipped"
            c.finished_at = datetime.now(UTC)
        await db.commit()

    for _ in range(4):
        assert (
            await client.get(
                f"/api/v1/devices/{device_id2}/work",
                headers={"Authorization": f"Bearer {token2}"},
            )
        ).status_code == 200

    w_end = await client.get(
        f"/api/v1/devices/{device_id2}/work",
        headers={"Authorization": f"Bearer {token2}"},
    )
    assert w_end.status_code == 204
    detail2 = (await client.get(f"/api/v1/jobs/{job_id2}")).json()
    assert detail2["status"] == "failed"


@pytest.mark.asyncio
async def test_p4_server_building_candidate_untouched_by_poll(
    client: AsyncClient, app_instance
) -> None:
    device_id, token, job_id = await _setup_toy_job(client, "alice_p4")
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        job.status = "running"
        cand = JobCandidate(
            job_id=job_id,
            recipe="fp32",
            status="running",
            artifact_path=None,
            benchmark_started_at=None,
        )
        db.add(cand)
        await db.commit()
        cid = cand.id

    w = await client.get(
        f"/api/v1/devices/{device_id}/work",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert w.status_code == 204

    async with app_instance.state.session_maker() as db:
        cand2 = (await db.execute(select(JobCandidate).where(JobCandidate.id == cid))).scalar_one()
        assert cand2.status == "running"
        assert cand2.retry_count == 0


@pytest.mark.asyncio
async def test_p5_other_device_poll_never_touches_this_device(
    client: AsyncClient, app_instance
) -> None:
    d1, tok1, job_id = await _setup_toy_job(client, "alice_p5")
    d2, tok2 = await pair_device(client, "bob_p5")
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )
    w1 = await client.get(f"/api/v1/devices/{d1}/work", headers={"Authorization": f"Bearer {tok1}"})
    assert w1.status_code == 200
    cid = w1.json()["candidate_id"]

    # Device 2 polls -> gets 204 and does NOT touch device 1's running candidate
    w2 = await client.get(f"/api/v1/devices/{d2}/work", headers={"Authorization": f"Bearer {tok2}"})
    assert w2.status_code == 204
    async with app_instance.state.session_maker() as db:
        cand = (await db.execute(select(JobCandidate).where(JobCandidate.id == cid))).scalar_one()
        assert cand.status == "running"
        assert cand.retry_count == 0


@pytest.mark.asyncio
async def test_p6_dead_candidate_in_cancelled_job_not_requeued(
    client: AsyncClient, app_instance
) -> None:
    device_id, token, job_id = await _setup_toy_job(client, "alice_p6")
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )
    w1 = await client.get(
        f"/api/v1/devices/{device_id}/work",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert w1.status_code == 200
    cid = w1.json()["candidate_id"]

    assert (await client.post(f"/api/v1/jobs/{job_id}/cancel")).status_code == 200

    w2 = await client.get(
        f"/api/v1/devices/{device_id}/work",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert w2.status_code == 204
    async with app_instance.state.session_maker() as db:
        cand = (await db.execute(select(JobCandidate).where(JobCandidate.id == cid))).scalar_one()
        assert cand.status == "running"
        assert cand.retry_count == 0


@pytest.mark.asyncio
async def test_p7_late_upload_for_requeued_candidate_returns_409(
    client: AsyncClient, app_instance
) -> None:
    device_id, token, job_id = await _setup_toy_job(client, "alice_p7")
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )
    w1 = await client.get(
        f"/api/v1/devices/{device_id}/work",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert w1.status_code == 200
    cid = w1.json()["candidate_id"]

    # Requeue manually via a second poll? No, if poll 2 returns it again it becomes running;
    # test when candidate is pending (requeued before being picked up again):
    # Actually poll 2 requeues AND returns it as running; to test late upload while pending,
    # simulate requeue to pending (e.g. another candidate was picked first or check status=='pending').
    async with app_instance.state.session_maker() as db:
        cand = (await db.execute(select(JobCandidate).where(JobCandidate.id == cid))).scalar_one()
        cand.status = "pending"
        cand.retry_count = 1
        cand.benchmark_started_at = None
        await db.commit()

    m = await client.post(
        f"/api/v1/jobs/{job_id}/candidates/{cid}/measurement",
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
    assert m.status_code == 409
    assert m.json()["error"] == "stale_measurement"


@pytest.mark.asyncio
async def test_p8_rate_limited_poll_recovers_nothing(
    client: AsyncClient, app_instance
) -> None:
    from dataclasses import replace

    app_instance.state.settings = replace(
        app_instance.state.settings, rate_limit_enabled=True, rl_work_per_min=1
    )
    device_id, token, job_id = await _setup_toy_job(client, "alice_p8")
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )
    w1 = await client.get(
        f"/api/v1/devices/{device_id}/work",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert w1.status_code == 200
    cid = w1.json()["candidate_id"]

    # Second poll hits 429 -> must not requeue or increment retry_count
    w2 = await client.get(
        f"/api/v1/devices/{device_id}/work",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert w2.status_code == 429
    async with app_instance.state.session_maker() as db:
        cand = (await db.execute(select(JobCandidate).where(JobCandidate.id == cid))).scalar_one()
        assert cand.status == "running"
        assert cand.retry_count == 0
