from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import func, select, update

from app.models import Artifact, Job
from tests.conftest import FakeClock, pair_device, set_auth_user

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def _toy_model_bytes() -> bytes:
    return (FIXTURES_DIR / "toy_cifar.onnx").read_bytes()


def _toy_dataset_bytes() -> bytes:
    return (FIXTURES_DIR / "toy_dataset.zip").read_bytes()


async def _upload_model(client: AsyncClient) -> str:
    resp = await client.post(
        "/api/v1/uploads/model",
        files={"file": ("toy_cifar.onnx", _toy_model_bytes(), "application/octet-stream")},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["upload_id"]


async def _upload_dataset(client: AsyncClient) -> str:
    resp = await client.post(
        "/api/v1/uploads/dataset",
        files={"file": ("toy_dataset.zip", _toy_dataset_bytes(), "application/zip")},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["upload_id"]


def _job_payload(device_id: int, model_id: str, dataset_id: str, *, latency: int = 20) -> dict:
    return {
        "device_id": device_id,
        "model_upload_id": model_id,
        "dataset_upload_id": dataset_id,
        "limit_latency_ms": latency,
        "limit_memory_mb": 500,
        "limit_accuracy_drop": 0.05,
    }


@pytest.mark.asyncio
async def test_q1_oversized_content_length_rejected_before_body_read(
    app_instance, client: AsyncClient
) -> None:
    set_auth_user(app_instance, "alice")

    async def _exploding_stream():
        raise AssertionError("request body must not be read when Content-Length exceeds cap")
        yield b""  # pragma: no cover

    resp = await client.post(
        "/api/v1/uploads/model",
        content=_exploding_stream(),
        headers={
            "Content-Length": str(500 * 1024 * 1024 + 2 * 1024 * 1024),
            "Content-Type": "multipart/form-data; boundary=testboundary",
        },
    )
    assert resp.status_code == 413
    assert resp.json()["error"] == "payload_too_large"


@pytest.mark.asyncio
async def test_q2_missing_content_length_returns_411(
    app_instance, client: AsyncClient
) -> None:
    set_auth_user(app_instance, "alice")

    async def _chunked_stream():
        yield b"--testboundary\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.onnx\"\r\n\r\nx\r\n--testboundary--\r\n"

    resp = await client.post(
        "/api/v1/uploads/model",
        content=_chunked_stream(),
        headers={"Content-Type": "multipart/form-data; boundary=testboundary"},
    )
    assert resp.status_code == 411
    assert resp.json()["error"] == "length_required"


@pytest.mark.asyncio
async def test_q3_unused_upload_quota_per_kind(app_instance, client: AsyncClient) -> None:
    set_auth_user(app_instance, "alice")
    m1 = await _upload_model(client)
    m2 = await _upload_model(client)

    resp = await client.post(
        "/api/v1/uploads/model",
        files={"file": ("toy_cifar.onnx", _toy_model_bytes(), "application/octet-stream")},
    )
    assert resp.status_code == 200
    m3 = resp.json()["upload_id"]
    assert m3 not in (m1, m2)

    # Dataset uploads have their own separate unused quota.
    await _upload_dataset(client)


@pytest.mark.asyncio
async def test_q4_upload_allowed_after_using_in_job(app_instance, client: AsyncClient) -> None:
    device_id, _ = await pair_device(client, "alice")
    m1 = await _upload_model(client)
    _m2 = await _upload_model(client)
    d1 = await _upload_dataset(client)

    create = await client.post("/api/v1/jobs", json=_job_payload(device_id, m1, d1))
    assert create.status_code == 201

    # One unused model was consumed by the job, so a new model upload succeeds.
    await _upload_model(client)


@pytest.mark.asyncio
async def test_q5_concurrent_uploads_respect_inflight_reservation(
    app_instance, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_auth_user(app_instance, "alice")
    app_instance.state.settings = replace(
        app_instance.state.settings,
        quota_unused_uploads=1,
    )

    from app.routes import uploads as uploads_mod

    orig_stream = uploads_mod.stream_upload_to_tmp
    entered = asyncio.Event()
    release = asyncio.Event()
    first = True

    async def _slow_stream(*args, **kwargs):
        nonlocal first
        if first:
            first = False
            entered.set()
            await release.wait()
        return await orig_stream(*args, **kwargs)

    monkeypatch.setattr(uploads_mod, "stream_upload_to_tmp", _slow_stream)

    async def _do_upload():
        return await client.post(
            "/api/v1/uploads/model",
            files={"file": ("toy_cifar.onnx", _toy_model_bytes(), "application/octet-stream")},
        )

    t1 = asyncio.create_task(_do_upload())
    await entered.wait()
    r2 = await _do_upload()
    release.set()
    r1 = await t1

    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses == [200, 429]


@pytest.mark.asyncio
async def test_q6_daily_upload_limit_and_reset(
    app_instance, client: AsyncClient, fake_clock: FakeClock
) -> None:
    set_auth_user(app_instance, "alice")
    app_instance.state.settings = replace(
        app_instance.state.settings,
        quota_unused_uploads=100,
    )

    for _ in range(15):
        await _upload_model(client)

    blocked = await client.post(
        "/api/v1/uploads/model",
        files={"file": ("toy_cifar.onnx", _toy_model_bytes(), "application/octet-stream")},
    )
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "upload_daily_limit"
    assert int(blocked.headers["Retry-After"]) >= 1

    fake_clock.advance(86400)
    await _upload_model(client)


@pytest.mark.asyncio
async def test_q7_rejected_uploads_do_not_consume_daily_count(
    app_instance, client: AsyncClient, fake_clock: FakeClock
) -> None:
    set_auth_user(app_instance, "alice")

    # 413 rejection
    async def _empty_stream():
        yield b""

    assert (
        await client.post(
            "/api/v1/uploads/model",
            content=_empty_stream(),
            headers={
                "Content-Length": str(500 * 1024 * 1024 + 2 * 1024 * 1024),
                "Content-Type": "multipart/form-data; boundary=b",
            },
        )
    ).status_code == 413

    # 411 rejection
    assert (
        await client.post(
            "/api/v1/uploads/model",
            content=_empty_stream(),
            headers={"Content-Type": "multipart/form-data; boundary=b"},
        )
    ).status_code == 411

    # Raise unused quota and verify all 15 daily slots are still available.
    app_instance.state.settings = replace(
        app_instance.state.settings,
        quota_unused_uploads=100,
    )
    for _ in range(15):
        await _upload_model(client)

    assert (
        await client.post(
            "/api/v1/uploads/model",
            files={"file": ("toy_cifar.onnx", _toy_model_bytes(), "application/octet-stream")},
        )
    ).status_code == 429


@pytest.mark.asyncio
async def test_q8_active_job_cap_preserves_uploads(app_instance, client: AsyncClient) -> None:
    device_id, _ = await pair_device(client, "alice")
    app_instance.state.settings = replace(
        app_instance.state.settings,
        quota_unused_uploads=10,
    )

    pairs = [(await _upload_model(client), await _upload_dataset(client)) for _ in range(3)]
    for m_id, d_id in pairs[:2]:
        assert (await client.post("/api/v1/jobs", json=_job_payload(device_id, m_id, d_id))).status_code == 201

    m3, d3 = pairs[2]
    blocked = await client.post("/api/v1/jobs", json=_job_payload(device_id, m3, d3))
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "too_many_active_jobs"
    assert int(blocked.headers["Retry-After"]) == 30

    async with app_instance.state.session_maker() as db:
        remaining = (
            await db.execute(
                select(Artifact.upload_id).where(Artifact.upload_id.in_([m3, d3]))
            )
        ).scalars().all()
    assert set(remaining) == {m3, d3}


@pytest.mark.asyncio
async def test_q9_finished_job_frees_active_slot(app_instance, client: AsyncClient) -> None:
    device_id, _ = await pair_device(client, "alice")
    app_instance.state.settings = replace(
        app_instance.state.settings,
        quota_unused_uploads=10,
    )

    m1, d1 = await _upload_model(client), await _upload_dataset(client)
    m2, d2 = await _upload_model(client), await _upload_dataset(client)
    m3, d3 = await _upload_model(client), await _upload_dataset(client)

    j1 = (await client.post("/api/v1/jobs", json=_job_payload(device_id, m1, d1))).json()["job_id"]
    assert (await client.post("/api/v1/jobs", json=_job_payload(device_id, m2, d2))).status_code == 201

    async with app_instance.state.session_maker() as db:
        await db.execute(update(Job).where(Job.id == j1).values(status="succeeded"))
        await db.commit()

    assert (await client.post("/api/v1/jobs", json=_job_payload(device_id, m3, d3))).status_code == 201


@pytest.mark.asyncio
async def test_q10_daily_job_limit(app_instance, client: AsyncClient) -> None:
    device_id, _ = await pair_device(client, "alice")
    app_instance.state.settings = replace(
        app_instance.state.settings,
        quota_unused_uploads=20,
        rl_uploads_per_day=50,
    )

    for _ in range(15):
        m_id, d_id = await _upload_model(client), await _upload_dataset(client)
        resp = await client.post("/api/v1/jobs", json=_job_payload(device_id, m_id, d_id))
        assert resp.status_code == 201
        job_id = resp.json()["job_id"]
        async with app_instance.state.session_maker() as db:
            await db.execute(update(Job).where(Job.id == job_id).values(status="succeeded"))
            await db.commit()

    m16, d16 = await _upload_model(client), await _upload_dataset(client)
    blocked = await client.post("/api/v1/jobs", json=_job_payload(device_id, m16, d16))
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "job_daily_limit"
    assert int(blocked.headers["Retry-After"]) >= 1


@pytest.mark.asyncio
async def test_q11_concurrent_job_creates_serialized_by_user_lock(
    app_instance, client: AsyncClient
) -> None:
    device_id, _ = await pair_device(client, "alice")
    app_instance.state.settings = replace(
        app_instance.state.settings,
        quota_unused_uploads=10,
    )

    m1, d1 = await _upload_model(client), await _upload_dataset(client)
    m2, d2 = await _upload_model(client), await _upload_dataset(client)
    m3, d3 = await _upload_model(client), await _upload_dataset(client)

    assert (await client.post("/api/v1/jobs", json=_job_payload(device_id, m1, d1))).status_code == 201

    async def _post_concurrent(m_id: str, d_id: str):
        async with AsyncClient(transport=ASGITransport(app=app_instance), base_url="http://testserver") as ac:
            return await ac.post("/api/v1/jobs", json=_job_payload(device_id, m_id, d_id))

    r2, r3 = await asyncio.gather(_post_concurrent(m2, d2), _post_concurrent(m3, d3))
    assert sorted([r2.status_code, r3.status_code]) == [201, 429]

    async with app_instance.state.session_maker() as db:
        active_count = (
            await db.execute(
                select(func.count()).select_from(Job).where(Job.status.in_(["pending", "running"]))
            )
        ).scalar_one()
    assert active_count == 2


@pytest.mark.asyncio
async def test_q12_idempotent_job_creation_sequential_and_concurrent(
    app_instance, client: AsyncClient
) -> None:
    device_id, _ = await pair_device(client, "alice")

    wake_calls = 0

    class _WakeSpy:
        def set(self) -> None:
            nonlocal wake_calls
            wake_calls += 1

    app_instance.state.worker_wakeup = _WakeSpy()

    m1, d1 = await _upload_model(client), await _upload_dataset(client)
    payload = _job_payload(device_id, m1, d1)
    headers = {"Idempotency-Key": "job-key-123"}

    r1, r2 = await asyncio.gather(
        client.post("/api/v1/jobs", json=payload, headers=headers),
        client.post("/api/v1/jobs", json=payload, headers=headers),
    )
    assert sorted([r1.status_code, r2.status_code]) == [200, 201]
    assert r1.json()["job_id"] == r2.json()["job_id"]

    # Sequential repeat also returns 200 with the same job_id.
    r3 = await client.post("/api/v1/jobs", json=payload, headers=headers)
    assert r3.status_code == 200
    assert r3.json()["job_id"] == r1.json()["job_id"]

    async with app_instance.state.session_maker() as db:
        total_jobs = (await db.execute(select(func.count()).select_from(Job))).scalar_one()
    assert total_jobs == 1
    assert wake_calls == 1


@pytest.mark.asyncio
async def test_q13_idempotency_mismatch_and_invalid_key(
    app_instance, client: AsyncClient
) -> None:
    device_id, _ = await pair_device(client, "alice")
    m1, d1 = await _upload_model(client), await _upload_dataset(client)

    bad = await client.post(
        "/api/v1/jobs",
        json=_job_payload(device_id, m1, d1),
        headers={"Idempotency-Key": "bad key with spaces!"},
    )
    assert bad.status_code == 400
    assert bad.json()["error"] == "invalid_idempotency_key"

    ok = await client.post(
        "/api/v1/jobs",
        json=_job_payload(device_id, m1, d1, latency=20),
        headers={"Idempotency-Key": "valid_key-1"},
    )
    assert ok.status_code == 201

    conflict = await client.post(
        "/api/v1/jobs",
        json=_job_payload(device_id, m1, d1, latency=99),
        headers={"Idempotency-Key": "valid_key-1"},
    )
    assert conflict.status_code == 422
    assert conflict.json()["error"] == "idempotency_key_reused"


@pytest.mark.asyncio
async def test_q14_master_switch_off_skips_quotas_keeps_idempotency(
    app_instance, client: AsyncClient
) -> None:
    device_id, _ = await pair_device(client, "alice")
    app_instance.state.settings = replace(
        app_instance.state.settings,
        rate_limit_enabled=False,
    )

    # Exceed unused upload quota (2) -> allowed when master switch is off.
    m1, d1 = await _upload_model(client), await _upload_dataset(client)
    m2, d2 = await _upload_model(client), await _upload_dataset(client)
    m3, d3 = await _upload_model(client), await _upload_dataset(client)

    # Exceed active job quota (2) -> allowed when master switch is off.
    r1 = await client.post("/api/v1/jobs", json=_job_payload(device_id, m1, d1), headers={"Idempotency-Key": "k1"})
    r2 = await client.post("/api/v1/jobs", json=_job_payload(device_id, m2, d2), headers={"Idempotency-Key": "k2"})
    r3 = await client.post("/api/v1/jobs", json=_job_payload(device_id, m3, d3), headers={"Idempotency-Key": "k3"})
    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r3.status_code == 201

    # Idempotency still applies when master switch is off.
    dup = await client.post("/api/v1/jobs", json=_job_payload(device_id, m1, d1), headers={"Idempotency-Key": "k1"})
    assert dup.status_code == 200
    assert dup.json()["job_id"] == r1.json()["job_id"]


@pytest.mark.asyncio
async def test_q15_replaces_oldest_unused_upload_at_limit(
    app_instance, client: AsyncClient
) -> None:
    set_auth_user(app_instance, "alice")
    m1 = await _upload_model(client)
    m2 = await _upload_model(client)

    async with app_instance.state.session_maker() as db:
        p1 = Path(
            (await db.execute(select(Artifact.path).where(Artifact.upload_id == m1))).scalar_one()
        )
        p2 = Path(
            (await db.execute(select(Artifact.path).where(Artifact.upload_id == m2))).scalar_one()
        )
    assert p1.exists() and p2.exists()

    resp = await client.post(
        "/api/v1/uploads/model",
        files={"file": ("toy_cifar.onnx", _toy_model_bytes(), "application/octet-stream")},
    )
    assert resp.status_code == 200
    m3 = resp.json()["upload_id"]

    assert not p1.exists()
    assert p2.exists()
    async with app_instance.state.session_maker() as db:
        rows = (
            await db.execute(
                select(Artifact.upload_id).where(Artifact.kind == "model")
            )
        ).scalars().all()
    assert set(rows) == {m2, m3}


@pytest.mark.asyncio
async def test_q16_replacement_only_affects_same_kind(
    app_instance, client: AsyncClient
) -> None:
    set_auth_user(app_instance, "alice")
    m1 = await _upload_model(client)
    m2 = await _upload_model(client)
    d1 = await _upload_dataset(client)

    async with app_instance.state.session_maker() as db:
        d1_path = Path(
            (await db.execute(select(Artifact.path).where(Artifact.upload_id == d1))).scalar_one()
        )

    m3 = await _upload_model(client)
    assert m3 not in (m1, m2)
    assert d1_path.exists()
    async with app_instance.state.session_maker() as db:
        ds_rows = (
            await db.execute(
                select(Artifact.upload_id).where(Artifact.kind == "dataset")
            )
        ).scalars().all()
    assert ds_rows == [d1]


@pytest.mark.asyncio
async def test_q17_job_used_upload_is_never_deleted(
    app_instance, client: AsyncClient
) -> None:
    device_id, _ = await pair_device(client, "alice")
    m1 = await _upload_model(client)
    d1 = await _upload_dataset(client)
    create = await client.post("/api/v1/jobs", json=_job_payload(device_id, m1, d1))
    assert create.status_code == 201
    job_id = create.json()["job_id"]

    async with app_instance.state.session_maker() as db:
        job_model_path = Path(
            (await db.execute(select(Job.model_path).where(Job.id == job_id))).scalar_one()
        )
    assert job_model_path.exists()

    m2 = await _upload_model(client)
    m3 = await _upload_model(client)
    m4 = await _upload_model(client)

    assert job_model_path.exists()
    async with app_instance.state.session_maker() as db:
        rows = (
            await db.execute(
                select(Artifact.upload_id).where(Artifact.kind == "model")
            )
        ).scalars().all()
    assert set(rows) == {m3, m4}
    assert m2 not in rows


@pytest.mark.asyncio
async def test_q18_inflight_uploads_never_deleted_and_concurrent_at_limit(
    app_instance, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_auth_user(app_instance, "alice")
    from app.routes import uploads as uploads_mod

    orig_stream = uploads_mod.stream_upload_to_tmp
    entered = asyncio.Event()
    release = asyncio.Event()
    pause_next = True

    async def _slow_stream(*args, **kwargs):
        if pause_next:
            entered.set()
            await release.wait()
        return await orig_stream(*args, **kwargs)

    monkeypatch.setattr(uploads_mod, "stream_upload_to_tmp", _slow_stream)

    async def _do_upload():
        return await client.post(
            "/api/v1/uploads/model",
            files={"file": ("toy_cifar.onnx", _toy_model_bytes(), "application/octet-stream")},
        )

    # (a) All 2 slots taken by in-flight uploads -> 3rd gets 429 with new message.
    t1 = asyncio.create_task(_do_upload())
    await entered.wait()
    entered.clear()
    t2 = asyncio.create_task(_do_upload())
    await entered.wait()

    blocked = await _do_upload()
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "too_many_unused_uploads"
    assert "Too many uploads in progress; wait for them to finish" in blocked.json()["error_description"]

    release.set()
    r1, r2 = await asyncio.gather(t1, t2)
    assert r1.status_code == 200 and r2.status_code == 200
    m1, m2 = r1.json()["upload_id"], r2.json()["upload_id"]

    # (b) Two concurrent uploads at the limit (m1, m2 stored) replace m1 & m2, not each other.
    entered.clear()
    release.clear()
    t3 = asyncio.create_task(_do_upload())
    await entered.wait()
    pause_next = False
    r4 = await _do_upload()
    release.set()
    r3 = await t3

    assert r3.status_code == 200 and r4.status_code == 200
    m3, m4 = r3.json()["upload_id"], r4.json()["upload_id"]
    async with app_instance.state.session_maker() as db:
        rows = (
            await db.execute(select(Artifact).where(Artifact.kind == "model"))
        ).scalars().all()
    assert {r.upload_id for r in rows} == {m3, m4}
    assert m1 not in {m3, m4} and m2 not in {m3, m4}
    assert all(Path(r.path).exists() for r in rows)


@pytest.mark.asyncio
async def test_q19_below_limit_and_other_user_untouched(
    app_instance, client: AsyncClient
) -> None:
    set_auth_user(app_instance, "bob")
    bob_m1 = await _upload_model(client)

    set_auth_user(app_instance, "alice")
    alice_m1 = await _upload_model(client)
    alice_m2 = await _upload_model(client)

    async with app_instance.state.session_maker() as db:
        rows = (
            await db.execute(select(Artifact).where(Artifact.kind == "model"))
        ).scalars().all()
    ids = {r.upload_id for r in rows}
    assert ids == {bob_m1, alice_m1, alice_m2}
    assert all(Path(r.path).exists() for r in rows)


@pytest.mark.asyncio
async def test_q20_replacement_commit_failure_preserves_oldest_file_and_row(
    app_instance, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_auth_user(app_instance, "alice")
    m1 = await _upload_model(client)
    m2 = await _upload_model(client)

    async with app_instance.state.session_maker() as db:
        p1 = Path(
            (await db.execute(select(Artifact.path).where(Artifact.upload_id == m1))).scalar_one()
        )
    assert p1.exists()

    from sqlalchemy.ext.asyncio import AsyncSession

    orig_commit = AsyncSession.commit

    async def _fail_on_delete_commit(self, *args, **kwargs):
        if self.deleted:
            raise RuntimeError("db commit failed")
        return await orig_commit(self, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "commit", _fail_on_delete_commit)

    with pytest.raises(RuntimeError, match="db commit failed"):
        await client.post(
            "/api/v1/uploads/model",
            files={"file": ("toy_cifar.onnx", _toy_model_bytes(), "application/octet-stream")},
        )

    assert p1.exists()
    async with app_instance.state.session_maker() as db:
        ids = (
            await db.execute(select(Artifact.upload_id).where(Artifact.kind == "model"))
        ).scalars().all()
    assert set(ids) == {m1, m2}


@pytest.mark.asyncio
async def test_q21_replaces_until_room_with_inflight_upload(
    app_instance, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_auth_user(app_instance, "alice")
    app_instance.state.settings = replace(
        app_instance.state.settings,
        quota_unused_uploads=3,
    )
    await _upload_model(client)
    await _upload_model(client)

    from app.routes import uploads as uploads_mod

    orig_stream = uploads_mod.stream_upload_to_tmp
    entered = asyncio.Event()
    release = asyncio.Event()
    pause_first = True

    async def _slow_stream(*args, **kwargs):
        nonlocal pause_first
        if pause_first:
            pause_first = False
            entered.set()
            await release.wait()
        return await orig_stream(*args, **kwargs)

    monkeypatch.setattr(uploads_mod, "stream_upload_to_tmp", _slow_stream)

    async def _do_upload():
        return await client.post(
            "/api/v1/uploads/model",
            files={"file": ("toy_cifar.onnx", _toy_model_bytes(), "application/octet-stream")},
        )

    t_slow = asyncio.create_task(_do_upload())
    await entered.wait()

    # Now 2 stored + 1 in-flight; lower quota back to 2 and start another upload.
    app_instance.state.settings = replace(
        app_instance.state.settings,
        quota_unused_uploads=2,
    )
    r_new = await _do_upload()
    release.set()
    r_slow = await t_slow

    assert r_slow.status_code == 200
    assert r_new.status_code == 200

    async with app_instance.state.session_maker() as db:
        count = (
            await db.execute(
                select(func.count()).select_from(Artifact).where(Artifact.kind == "model")
            )
        ).scalar_one()
    assert count == 2


@pytest.mark.asyncio
async def test_q22_replace_vs_job_create_race_serializes_on_user_lock(
    app_instance, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    device_id, _ = await pair_device(client, "alice")
    m1 = await _upload_model(client)
    m2 = await _upload_model(client)
    d1 = await _upload_dataset(client)

    # Return the already-persisted User directly from current_user so the test
    # isolates the FOR UPDATE lock inside create_job vs upload_gate (not upsert_user).
    from app.auth import current_user
    from app.models import User

    async with app_instance.state.session_maker() as db:
        alice_user = (
            await db.execute(select(User).where(User.email == "alice@example.com"))
        ).scalar_one()

    app_instance.dependency_overrides[current_user] = lambda: alice_user

    from sqlalchemy.ext.asyncio import AsyncSession

    orig_flush = AsyncSession.flush
    flushed_job = asyncio.Event()
    release_job = asyncio.Event()

    async def _slow_job_flush(self, *args, **kwargs):
        has_job = any(isinstance(obj, Job) for obj in self.new)
        res = await orig_flush(self, *args, **kwargs)
        if has_job:
            flushed_job.set()
            await release_job.wait()
        return res

    monkeypatch.setattr(AsyncSession, "flush", _slow_job_flush)

    async def _post_job():
        async with AsyncClient(transport=ASGITransport(app=app_instance), base_url="http://testserver") as ac:
            return await ac.post("/api/v1/jobs", json=_job_payload(device_id, m1, d1))

    t_job = asyncio.create_task(_post_job())
    await flushed_job.wait()

    async def _post_upload():
        async with AsyncClient(transport=ASGITransport(app=app_instance), base_url="http://testserver") as ac:
            return await ac.post(
                "/api/v1/uploads/model",
                files={"file": ("toy_cifar.onnx", _toy_model_bytes(), "application/octet-stream")},
            )

    t_upload = asyncio.create_task(_post_upload())
    await asyncio.sleep(0.05)
    release_job.set()

    r_job, r_upload = await asyncio.gather(t_job, t_upload)
    assert r_job.status_code == 201, r_job.text
    assert r_upload.status_code == 200, r_upload.text

    job_id = r_job.json()["job_id"]
    async with app_instance.state.session_maker() as db:
        job_model = Path(
            (await db.execute(select(Job.model_path).where(Job.id == job_id))).scalar_one()
        )
    assert job_model.exists()
