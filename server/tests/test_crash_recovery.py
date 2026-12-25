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

    hit_last = asyncio.Event()
    orig_is_cancelled = runner_mod._is_cancelled

    async def _pause_on_last(sm, jid):
        res = await orig_is_cancelled(sm, jid)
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

    # Mark fp32 as running on Pi right before step 5, then force upload_measurement to hold
    # the Job FOR UPDATE lock while step 5's finalize_if_done waits on that lock.
    from app.routes import work as work_mod

    ready_for_race = asyncio.Event()
    upload_holds_lock = asyncio.Event()
    step5_calling_finalize = asyncio.Event()
    orig_is_cancelled = runner_mod._is_cancelled
    orig_runner_finalize = runner_mod.finalize_if_done
    orig_work_finalize = work_mod.finalize_if_done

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
        return res

    async def _work_finalize_holding_lock(db, jid):
        upload_holds_lock.set()
        await step5_calling_finalize.wait()
        await asyncio.sleep(0.05)
        return await orig_work_finalize(db, jid)

    async def _runner_finalize_waiting_lock(db, jid):
        ready_for_race.set()
        await upload_holds_lock.wait()
        step5_calling_finalize.set()
        return await orig_runner_finalize(db, jid)

    monkeypatch.setattr(runner_mod, "_is_cancelled", _hook_last)
    monkeypatch.setattr(work_mod, "finalize_if_done", _work_finalize_holding_lock)
    monkeypatch.setattr(runner_mod, "finalize_if_done", _runner_finalize_waiting_lock)
    capture_json_logs.clear()

    runner_task = asyncio.create_task(
        run_job(
            job_id,
            app_instance.state.session_maker,
            app_instance.state.settings.artifact_dir,
            await_device=True,
        )
    )
    await ready_for_race.wait()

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


@pytest.mark.asyncio
async def test_s1_cancelled_error_mid_build_keeps_dataset_and_running_status(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, job_id = await _setup_toy_job(client, "alice_s1")
    from app.optimizer import runner as runner_mod

    entered_k1 = asyncio.Event()
    orig_build = runner_mod.build_candidate
    loop = asyncio.get_running_loop()

    def _slow_k1(recipe, *args, **kwargs):
        if recipe == "int8_k1":
            loop.call_soon_threadsafe(entered_k1.set)
            import time

            time.sleep(0.3)
        return orig_build(recipe, *args, **kwargs)

    monkeypatch.setattr(runner_mod, "build_candidate", _slow_k1)
    task = asyncio.create_task(
        run_job(
            job_id,
            app_instance.state.session_maker,
            app_instance.state.settings.artifact_dir,
            await_device=False,
        )
    )
    await entered_k1.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.status == "running"
        assert job.dataset_path is not None
        assert Path(job.dataset_path).exists()


@pytest.mark.asyncio
async def test_s2_recovery_and_resume_preserves_built_candidates(
    client: AsyncClient, app_instance, capture_json_logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.worker import recover_interrupted_jobs

    _, _, job_id = await _setup_toy_job(client, "alice_s2")
    from app.optimizer import runner as runner_mod

    entered_k1 = asyncio.Event()
    orig_build = runner_mod.build_candidate
    loop = asyncio.get_running_loop()

    def _slow_k1(recipe, *args, **kwargs):
        if recipe == "int8_k1":
            loop.call_soon_threadsafe(entered_k1.set)
            import time

            time.sleep(0.3)
        return orig_build(recipe, *args, **kwargs)

    monkeypatch.setattr(runner_mod, "build_candidate", _slow_k1)
    task = asyncio.create_task(
        run_job(
            job_id,
            app_instance.state.session_maker,
            app_instance.state.settings.artifact_dir,
            await_device=False,
        )
    )
    await entered_k1.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    async with app_instance.state.session_maker() as db:
        fp32_before = (
            await db.execute(
                select(JobCandidate).where(JobCandidate.job_id == job_id, JobCandidate.recipe == "fp32")
            )
        ).scalar_one()
        assert fp32_before.artifact_path is not None
        fp32_acc_before = fp32_before.accuracy
        fp32_art_before = fp32_before.artifact_path

    built_on_resume: list[str] = []

    def _track_build(recipe, *args, **kwargs):
        built_on_resume.append(recipe)
        return orig_build(recipe, *args, **kwargs)

    monkeypatch.setattr(runner_mod, "build_candidate", _track_build)
    capture_json_logs.clear()
    await recover_interrupted_jobs(app_instance.state.session_maker)

    restarted = capture_json_logs.events("job_restarted")
    assert len(restarted) == 1
    assert restarted[0]["job_id"] == job_id
    assert restarted[0]["restart_count"] == 1

    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=False,
    )

    assert "fp32" not in built_on_resume
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.status == "succeeded"
        assert job.restart_count == 1
        assert job.dataset_path is None
        fp32_after = (
            await db.execute(
                select(JobCandidate).where(JobCandidate.job_id == job_id, JobCandidate.recipe == "fp32")
            )
        ).scalar_one()
        assert fp32_after.accuracy == fp32_acc_before
        assert fp32_after.artifact_path == fp32_art_before


@pytest.mark.asyncio
async def test_s3_waiting_for_pi_job_untouched_by_recovery(
    client: AsyncClient, app_instance
) -> None:
    from app.worker import recover_interrupted_jobs

    _, _, job_id = await _setup_toy_job(client, "alice_s3_cr")
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )

    await recover_interrupted_jobs(app_instance.state.session_maker)
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.status == "running"
        assert job.restart_count == 0
        assert job.dataset_path is None


@pytest.mark.asyncio
async def test_s4_pi_running_and_completed_candidates_unchanged_during_recovery(
    client: AsyncClient, app_instance
) -> None:
    from app.worker import recover_interrupted_jobs

    _, _, job_id = await _setup_toy_job(client, "alice_s4_cr")
    started_at_k1 = datetime.now(UTC)
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        job.status = "running"
        c1 = JobCandidate(
            job_id=job_id,
            recipe="fp32",
            status="completed",
            artifact_path="/tmp/fake_fp32.onnx",
            accuracy=0.95,
            latency_p50_ms=10.0,
        )
        c2 = JobCandidate(
            job_id=job_id,
            recipe="int8_k1",
            status="running",
            artifact_path="/tmp/fake_k1.onnx",
            benchmark_started_at=started_at_k1,
        )
        c3 = JobCandidate(
            job_id=job_id,
            recipe="int8_k2",
            status="running",
            artifact_path=None,
        )
        db.add_all([c1, c2, c3])
        await db.commit()
        c1_id, c2_id, c3_id = c1.id, c2.id, c3.id

    await recover_interrupted_jobs(app_instance.state.session_maker)
    async with app_instance.state.session_maker() as db:
        r1 = (await db.execute(select(JobCandidate).where(JobCandidate.id == c1_id))).scalar_one()
        r2 = (await db.execute(select(JobCandidate).where(JobCandidate.id == c2_id))).scalar_one()
        r3 = (await db.execute(select(JobCandidate).where(JobCandidate.id == c3_id))).scalar_one()
        assert r1.status == "completed" and r1.latency_p50_ms == 10.0
        assert r2.status == "running" and r2.benchmark_started_at == started_at_k1
        assert r3.status == "pending"

    # Resume the job and verify c1 (completed) and c2 (running on Pi) are still untouched
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )
    async with app_instance.state.session_maker() as db:
        r1_after = (await db.execute(select(JobCandidate).where(JobCandidate.id == c1_id))).scalar_one()
        r2_after = (await db.execute(select(JobCandidate).where(JobCandidate.id == c2_id))).scalar_one()
        assert r1_after.status == "completed"
        assert r1_after.accuracy == 0.95
        assert r1_after.latency_p50_ms == 10.0
        assert r1_after.artifact_path == "/tmp/fake_fp32.onnx"
        assert r2_after.status == "running"
        assert r2_after.benchmark_started_at == started_at_k1
        assert r2_after.artifact_path == "/tmp/fake_k1.onnx"


@pytest.mark.asyncio
async def test_s5_restart_limit_reached_fails_job_and_deletes_dataset(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    from app.worker import recover_interrupted_jobs

    _, _, job_id = await _setup_toy_job(client, "alice_s5_cr")
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        job.status = "running"
        job.restart_count = 2
        ds_path = Path(job.dataset_path)
        assert ds_path.exists()
        await db.commit()

    capture_json_logs.clear()
    await recover_interrupted_jobs(app_instance.state.session_maker)

    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.status == "failed"
        assert "stopped several times" in (job.failure_reason or "").lower()
        assert job.dataset_path is None
        assert not ds_path.exists()

    finished = capture_json_logs.events("job_finished")
    assert len(finished) == 1
    assert finished[0]["status"] == "failed"


@pytest.mark.asyncio
async def test_s6_all_candidates_built_resume_skips_validation_and_scan(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, job_id = await _setup_toy_job(client, "alice_s6_cr")
    from app.optimizer import runner as runner_mod

    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )
    ds_file = app_instance.state.settings.artifact_dir / str(job_id) / "leftover_dataset.zip"
    ds_file.parent.mkdir(parents=True, exist_ok=True)
    ds_file.write_bytes(b"zip")
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        job.dataset_path = str(ds_file)
        await db.commit()

    def _never_validate(*a, **k):
        raise AssertionError("load_and_validate_dataset should not be called")

    def _never_scan(*a, **k):
        raise AssertionError("run_sensitivity_scan should not be called")

    monkeypatch.setattr(runner_mod, "load_and_validate_dataset", _never_validate)
    monkeypatch.setattr(runner_mod, "run_sensitivity_scan", _never_scan)

    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.dataset_path is None
        assert not ds_file.exists()


@pytest.mark.asyncio
async def test_s7_sensitivity_json_present_skips_scan(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, job_id = await _setup_toy_job(client, "alice_s7_cr")
    from app.optimizer import runner as runner_mod

    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        job.sensitivity_json = [
            {"node": "conv1", "op_type": "Conv", "sensitivity": 0.1},
        ]
        await db.commit()

    def _never_scan(*a, **k):
        raise AssertionError("run_sensitivity_scan should not be called when sensitivity_json is set")

    monkeypatch.setattr(runner_mod, "run_sensitivity_scan", _never_scan)
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=False,
    )
    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["status"] == "succeeded"


@pytest.mark.asyncio
async def test_s8_error_escaping_run_job_triggers_worker_recovery_and_finishes(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import worker as worker_mod
    from app.optimizer import runner as runner_mod

    _, _, job_id = await _setup_toy_job(client, "alice_s8_cr")
    async with app_instance.state.session_maker() as db:
        ds_path = Path((await db.execute(select(Job.dataset_path).where(Job.id == job_id))).scalar_one())

    wakeup = asyncio.Event()
    calls = 0
    ds_survived = False
    orig_validate = runner_mod.load_and_validate_dataset
    orig_fail = runner_mod.fail_job_if_active
    orig_run_job = worker_mod.run_job

    def _validate_boom_once(*args, **kwargs):
        if calls == 1:
            raise RuntimeError("transient error")
        return orig_validate(*args, **kwargs)

    async def _fail_save_once(sm, jid, reason, **kwargs):
        if calls == 1:
            raise RuntimeError("db save failed")
        return await orig_fail(sm, jid, reason, **kwargs)

    async def _real_run_job_wrapper(jid, sm, adir, **kwargs):
        nonlocal calls, ds_survived
        calls += 1
        if calls == 1:
            await orig_run_job(jid, sm, adir, await_device=False)
            return
        # Before attempt 2 starts (after worker recovery), dataset must still exist!
        ds_survived = ds_path.exists()
        await orig_run_job(jid, sm, adir, await_device=False)
        wakeup.set()
        raise asyncio.CancelledError()

    monkeypatch.setattr(runner_mod, "load_and_validate_dataset", _validate_boom_once)
    monkeypatch.setattr(runner_mod, "fail_job_if_active", _fail_save_once)
    monkeypatch.setattr(worker_mod, "run_job", _real_run_job_wrapper)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(
            worker_mod.run_worker_loop(
                app_instance.state.session_maker,
                app_instance.state.settings.artifact_dir,
                wakeup,
            ),
            timeout=5.0,
        )

    assert calls == 2
    assert ds_survived is True
    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["status"] == "succeeded"
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.restart_count == 1


@pytest.mark.asyncio
async def test_s9_db_down_during_recovery_keeps_worker_alive(
    client: AsyncClient, app_instance, capture_json_logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import worker as worker_mod

    wakeup = asyncio.Event()
    rec_calls = 0
    orig_recover = worker_mod.recover_interrupted_jobs

    async def _flaky_recover(sm):
        nonlocal rec_calls
        rec_calls += 1
        if rec_calls == 1:
            raise RuntimeError("db temporarily down")
        await orig_recover(sm)
        raise asyncio.CancelledError()

    monkeypatch.setattr(worker_mod, "recover_interrupted_jobs", _flaky_recover)
    capture_json_logs.clear()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(
            worker_mod.run_worker_loop(
                app_instance.state.session_maker,
                app_instance.state.settings.artifact_dir,
                wakeup,
            ),
            timeout=2.0,
        )

    assert rec_calls == 2
    assert len(capture_json_logs.events("worker_crash")) == 1


@pytest.mark.asyncio
async def test_s10_normal_finish_and_validation_failure_delete_dataset(
    client: AsyncClient, app_instance
) -> None:
    _, _, job_id = await _setup_toy_job(client, "alice_s10_cr")
    async with app_instance.state.session_maker() as db:
        ds_path = Path((await db.execute(select(Job.dataset_path).where(Job.id == job_id))).scalar_one())
        assert ds_path.exists()

    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=False,
    )
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.status == "succeeded"
        assert job.dataset_path is None
        assert not ds_path.exists()


@pytest.mark.asyncio
async def test_s11_final_job_with_leftover_dataset_cleaned_by_recovery(
    client: AsyncClient, app_instance
) -> None:
    from app.worker import recover_interrupted_jobs

    _, _, job_id = await _setup_toy_job(client, "alice_s11_cr")
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        job.status = "succeeded"
        job.finished_at = datetime.now(UTC)
        ds_path = Path(job.dataset_path)
        assert ds_path.exists()
        await db.commit()

    await recover_interrupted_jobs(app_instance.state.session_maker)
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.dataset_path is None
        assert not ds_path.exists()


def _make_job(status: str = "running", dataset_path: str | None = None) -> Job:
    return Job(
        id=1,
        owner_id=1,
        device_id=1,
        model_path="/tmp/m.onnx",
        dataset_path=dataset_path,
        limit_latency_ms=25,
        limit_memory_mb=500,
        limit_accuracy_drop=0.05,
        status=status,
    )


def test_a1_benchmark_silent_threshold() -> None:
    from datetime import timedelta
    from app.routes.jobs import compute_device_alert

    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    job = _make_job("running")
    c_19 = JobCandidate(
        job_id=1,
        recipe="fp32",
        status="running",
        artifact_path="/tmp/fp32.onnx",
        benchmark_started_at=now - timedelta(minutes=19),
    )
    assert compute_device_alert(now, job, [c_19], now - timedelta(minutes=19), []) is None

    c_21 = JobCandidate(
        job_id=1,
        recipe="fp32",
        status="running",
        artifact_path="/tmp/fp32.onnx",
        benchmark_started_at=now - timedelta(minutes=21),
    )
    alert = compute_device_alert(now, job, [c_21], now - timedelta(minutes=21), [])
    assert alert == {"kind": "benchmark_silent", "silent_for_s": 21 * 60}


def test_a2_device_offline_threshold_and_never_seen() -> None:
    from datetime import timedelta
    from app.routes.jobs import compute_device_alert

    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    job = _make_job("running")
    waiting = JobCandidate(
        job_id=1,
        recipe="fp32",
        status="pending",
        artifact_path="/tmp/fp32.onnx",
    )
    assert compute_device_alert(now, job, [waiting], now - timedelta(minutes=2), []) is None

    a_4m = compute_device_alert(now, job, [waiting], now - timedelta(minutes=4), [])
    assert a_4m == {"kind": "device_offline", "silent_for_s": 4 * 60}

    a_never = compute_device_alert(now, job, [waiting], None, [])
    assert a_never == {"kind": "device_offline", "silent_for_s": None}


def test_a3_busy_with_other_job_including_cancelled_suppresses_offline() -> None:
    from datetime import timedelta
    from app.routes.jobs import compute_device_alert

    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    job = _make_job("running")
    waiting = JobCandidate(job_id=1, recipe="fp32", status="pending", artifact_path="/tmp/fp32.onnx")
    other_running = JobCandidate(
        job_id=2,
        recipe="fp32",
        status="running",
        artifact_path="/tmp/other.onnx",
        benchmark_started_at=now - timedelta(minutes=10),
    )
    assert (
        compute_device_alert(now, job, [waiting], now - timedelta(minutes=10), [other_running])
        is None
    )


@pytest.mark.asyncio
async def test_a3_endpoint_cancelled_other_job_running_on_pi_suppresses_offline(
    client: AsyncClient, app_instance
) -> None:
    from datetime import timedelta
    from app.models import Device

    device_id, _, job1_id = await _setup_toy_job(client, "alice_a3_ep")
    await run_job(
        job1_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )

    now = datetime.now(UTC)
    async with app_instance.state.session_maker() as db:
        dev = (await db.execute(select(Device).where(Device.id == device_id))).scalar_one()
        dev.last_seen_at = now - timedelta(minutes=10)
        j2 = Job(
            owner_id=dev.owner_id,
            device_id=device_id,
            model_path="/tmp/m.onnx",
            limit_latency_ms=25,
            limit_memory_mb=500,
            limit_accuracy_drop=0.05,
            status="cancelled",
            finished_at=now - timedelta(minutes=5),
        )
        db.add(j2)
        await db.flush()
        db.add(
            JobCandidate(
                job_id=j2.id,
                recipe="fp32",
                status="running",
                artifact_path="/tmp/other.onnx",
                benchmark_started_at=now - timedelta(minutes=10),
            )
        )
        await db.commit()

    resp = await client.get(f"/api/v1/jobs/{job1_id}")
    assert resp.status_code == 200
    assert resp.json()["device_alert"] is None


def test_a4_other_benchmark_over_20m_shows_device_offline() -> None:
    from datetime import timedelta
    from app.routes.jobs import compute_device_alert

    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    job = _make_job("running")
    waiting = JobCandidate(job_id=1, recipe="fp32", status="pending", artifact_path="/tmp/fp32.onnx")
    other_stale = JobCandidate(
        job_id=2,
        recipe="fp32",
        status="running",
        artifact_path="/tmp/other.onnx",
        benchmark_started_at=now - timedelta(minutes=25),
    )
    alert = compute_device_alert(now, job, [waiting], now - timedelta(minutes=25), [other_stale])
    assert alert == {"kind": "device_offline", "silent_for_s": 25 * 60}


def test_a5_server_still_building_never_alerts() -> None:
    from datetime import timedelta
    from app.routes.jobs import compute_device_alert

    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    job = _make_job("running", dataset_path="/tmp/ds.zip")
    building = JobCandidate(job_id=1, recipe="fp32", status="running", artifact_path=None)
    assert compute_device_alert(now, job, [building], now - timedelta(hours=5), []) is None


def test_a6_pending_or_final_job_never_alerts() -> None:
    from datetime import timedelta
    from app.routes.jobs import compute_device_alert

    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    waiting = JobCandidate(job_id=1, recipe="fp32", status="pending", artifact_path="/tmp/fp32.onnx")
    for status in ("pending", "succeeded", "no_fit", "failed", "cancelled"):
        assert compute_device_alert(now, _make_job(status), [waiting], None, []) is None


@pytest.mark.asyncio
async def test_a7_endpoint_returns_device_alert_respects_env_and_changes_no_row(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace
    from datetime import timedelta
    from app.config import get_settings
    from app.models import Device

    device_id, _, job_id = await _setup_toy_job(client, "alice_a7")
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )

    monkeypatch.setenv("EDGEMASON_BENCHMARK_SILENT_AFTER_MIN", "1")
    monkeypatch.setenv("EDGEMASON_DEVICE_OFFLINE_AFTER_MIN", "1")
    cfg = get_settings()
    app_instance.state.settings = replace(
        app_instance.state.settings,
        benchmark_silent_after_min=cfg.benchmark_silent_after_min,
        device_offline_after_min=cfg.device_offline_after_min,
    )

    async with app_instance.state.session_maker() as db:
        dev = (await db.execute(select(Device).where(Device.id == device_id))).scalar_one()
        dev.last_seen_at = datetime.now(UTC) - timedelta(minutes=2)
        await db.commit()

    resp = await client.get(f"/api/v1/jobs/{job_id}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "running"
    assert body["device_alert"]["kind"] == "device_offline"
    assert body["device_alert"]["silent_for_s"] >= 100

    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.status == "running"


@pytest.mark.asyncio
async def test_a8_note_is_null_for_cancelled_job_with_pending_candidates(
    client: AsyncClient, app_instance
) -> None:
    _, _, job_id = await _setup_toy_job(client, "alice_a8")
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )
    assert (await client.post(f"/api/v1/jobs/{job_id}/cancel")).status_code == 200
    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["status"] == "cancelled"
    assert any(c["status"] == "pending" for c in detail["candidates"])
    assert detail["note"] is None


@pytest.mark.asyncio
async def test_k1_cancel_pending_job_deletes_dataset_and_clears_path(
    client: AsyncClient, app_instance
) -> None:
    _, _, job_id = await _setup_toy_job(client, "alice_k1")
    async with app_instance.state.session_maker() as db:
        ds_path = Path((await db.execute(select(Job.dataset_path).where(Job.id == job_id))).scalar_one())
        assert ds_path.exists()

    resp = await client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert resp.status_code == 200
    assert resp.json() == {"id": job_id, "status": "cancelled"}

    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.dataset_path is None
        assert job.progress_label == "cancelled by user"
        assert not ds_path.exists()


@pytest.mark.asyncio
async def test_k2_cancel_waiting_job_sets_label_and_keeps_completed_downloads(
    client: AsyncClient, app_instance
) -> None:
    device_id, token, job_id = await _setup_toy_job(client, "alice_k2")
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )

    w = await client.get(f"/api/v1/devices/{device_id}/work", headers={"Authorization": f"Bearer {token}"})
    assert w.status_code == 200
    work = w.json()
    m = await client.post(
        f"/api/v1/jobs/{work['job_id']}/candidates/{work['candidate_id']}/measurement",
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
    assert m.status_code == 202

    c_resp = await client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert c_resp.status_code == 200
    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["status"] == "cancelled"
    assert detail["progress_label"] == "cancelled by user"

    completed = [c for c in detail["candidates"] if c["status"] == "completed"]
    assert len(completed) == 1
    assert completed[0]["download_url"] is not None
    dl = await client.get(completed[0]["download_url"])
    assert dl.status_code == 200
    assert len(dl.content) > 0


@pytest.mark.asyncio
async def test_k3_other_users_cancel_returns_404(
    client: AsyncClient, app_instance
) -> None:
    from tests.conftest import set_auth_user

    _, _, job_id = await _setup_toy_job(client, "alice_k3")
    set_auth_user(app_instance, "bob_k3")
    resp = await client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_bug1_cancel_during_validation_failure_keeps_cancelled_and_cleans_dataset(
    client: AsyncClient, app_instance, capture_json_logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.optimizer import runner as runner_mod
    from app.optimizer.dataset import DatasetEvalError

    _, _, job_id = await _setup_toy_job(client, "alice_bug1a")
    async with app_instance.state.session_maker() as db:
        ds_path = Path((await db.execute(select(Job.dataset_path).where(Job.id == job_id))).scalar_one())

    entered = asyncio.Event()
    proceed = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _slow_failing_validate(*args, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        import time

        deadline = time.monotonic() + 2.0
        while not proceed.is_set() and time.monotonic() < deadline:
            time.sleep(0.01)
        raise DatasetEvalError("bad eval split")

    monkeypatch.setattr(runner_mod, "load_and_validate_dataset", _slow_failing_validate)
    capture_json_logs.clear()

    task = asyncio.create_task(
        run_job(
            job_id,
            app_instance.state.session_maker,
            app_instance.state.settings.artifact_dir,
            await_device=False,
        )
    )
    await entered.wait()
    c_resp = await client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert c_resp.status_code == 200
    proceed.set()
    await task

    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.status == "cancelled"
        assert job.dataset_path is None
        assert not ds_path.exists()

    finished = capture_json_logs.events("job_finished")
    assert len(finished) == 1
    assert finished[0]["status"] == "cancelled"


@pytest.mark.asyncio
async def test_bug1_cancel_followed_by_unexpected_exception_keeps_cancelled_and_cleans_dataset(
    client: AsyncClient, app_instance, capture_json_logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.optimizer import runner as runner_mod

    _, _, job_id = await _setup_toy_job(client, "alice_bug1b")
    async with app_instance.state.session_maker() as db:
        ds_path = Path((await db.execute(select(Job.dataset_path).where(Job.id == job_id))).scalar_one())

    entered = asyncio.Event()
    proceed = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _slow_boom(*args, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        import time

        deadline = time.monotonic() + 2.0
        while not proceed.is_set() and time.monotonic() < deadline:
            time.sleep(0.01)
        raise RuntimeError("unexpected crash")

    monkeypatch.setattr(runner_mod, "load_and_validate_dataset", _slow_boom)
    capture_json_logs.clear()

    task = asyncio.create_task(
        run_job(
            job_id,
            app_instance.state.session_maker,
            app_instance.state.settings.artifact_dir,
            await_device=False,
        )
    )
    await entered.wait()
    assert (await client.post(f"/api/v1/jobs/{job_id}/cancel")).status_code == 200
    proceed.set()
    await task

    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.status == "cancelled"
        assert job.dataset_path is None
        assert not ds_path.exists()

    finished = capture_json_logs.events("job_finished")
    assert len(finished) == 1
    assert finished[0]["status"] == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("await_device", [True, False])
async def test_bug2_cancel_before_step5_cleans_dataset(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch, await_device: bool
) -> None:
    from app.optimizer import runner as runner_mod

    _, _, job_id = await _setup_toy_job(client, f"alice_bug2_{await_device}")
    async with app_instance.state.session_maker() as db:
        ds_path = Path((await db.execute(select(Job.dataset_path).where(Job.id == job_id))).scalar_one())

    orig_ram = runner_mod._get_device_ram_mb
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=await_device,
    )
    # Restore dataset_path on the job and set status='running', then cancel inside _get_device_ram_mb
    ds_path.parent.mkdir(parents=True, exist_ok=True)
    ds_path.write_bytes(b"zip")
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        job.status = "running"
        job.dataset_path = str(ds_path)
        await db.commit()

    async def _cancel_now(db, did):
        res = await orig_ram(db, did)
        assert (await client.post(f"/api/v1/jobs/{job_id}/cancel")).status_code == 200
        return res

    monkeypatch.setattr(runner_mod, "_get_device_ram_mb", _cancel_now)
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=await_device,
    )

    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.status == "cancelled"
        assert job.dataset_path is None
        assert not ds_path.exists()


@pytest.mark.asyncio
async def test_bug3_resumed_all_built_job_sets_progress_current_to_total(
    client: AsyncClient, app_instance
) -> None:
    _, _, job_id = await _setup_toy_job(client, "alice_bug3")
    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )
    # Simulate interrupted resume where progress_current was reset/stale < progress_total
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        job.progress_current = 2
        await db.commit()

    await run_job(
        job_id,
        app_instance.state.session_maker,
        app_instance.state.settings.artifact_dir,
        await_device=True,
    )
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.status == "running"
        assert job.progress_total > 0
        assert job.progress_current == job.progress_total
