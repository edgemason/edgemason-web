"""A test never closes early, never hangs, and finishes exactly once (F1, F2, F4, K1-K3)."""

import asyncio
from datetime import UTC, datetime

from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.models import Job, JobCandidate
from app.optimizer.rank import finalize_if_done
from tests.conftest import set_auth_user
from tests.job_seed import auth, measurement, seed_job


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["on_pi", "unbuilt"])
async def test_f1_result_does_not_close_job_while_another_candidate_is_open(
    client: AsyncClient, app_instance, other: str
) -> None:
    _, token, job_id, cids = await seed_job(client, app_instance, ["on_pi", other])

    resp = await client.post(
        f"/api/v1/jobs/{job_id}/candidates/{cids[0]}/measurement", json=measurement(), headers=auth(token)
    )
    assert resp.status_code == 202

    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["status"] == "running"
    assert detail["winner_candidate_id"] is None


@pytest.mark.asyncio
async def test_f2_two_last_results_at_once_finish_the_job_exactly_once(
    client: AsyncClient, app_instance
) -> None:
    _, _, job_id, cids = await seed_job(client, app_instance, ["on_pi", "unbuilt"])
    session_maker = app_instance.state.session_maker
    first_holds_lock = asyncio.Event()

    async def _skip(cand_id: int, db) -> bool:
        cand = (await db.execute(select(JobCandidate).where(JobCandidate.id == cand_id))).scalar_one()
        cand.status = "skipped"
        _, _, became_final = await finalize_if_done(db, job_id)
        return became_final

    async def _first() -> bool:
        async with session_maker() as db:
            became_final = await _skip(cids[0], db)
            first_holds_lock.set()
            await asyncio.sleep(0.3)
            await db.commit()
            return became_final

    async def _second() -> bool:
        await first_holds_lock.wait()
        async with session_maker() as db:
            became_final = await _skip(cids[1], db)
            await db.commit()
            return became_final

    results = await asyncio.gather(_first(), _second())

    assert sorted(results) == [False, True]
    assert (await client.get(f"/api/v1/jobs/{job_id}")).json()["status"] == "failed"


@pytest.mark.asyncio
async def test_f4_cancel_never_overwrites_a_result_being_finalized(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    _, _, job_id, _ = await seed_job(client, app_instance, ["completed"])
    capture_json_logs.clear()

    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id).with_for_update())).scalar_one()
        job.status = "succeeded"
        job.finished_at = datetime.now(UTC)
        await db.flush()
        cancel = asyncio.create_task(client.post(f"/api/v1/jobs/{job_id}/cancel"))
        await asyncio.sleep(0.3)
        await db.commit()
    resp = await cancel

    assert resp.json() == {"id": job_id, "status": "succeeded"}
    assert (await client.get(f"/api/v1/jobs/{job_id}")).json()["status"] == "succeeded"
    assert capture_json_logs.events("job_finished") == []


@pytest.mark.asyncio
async def test_f4_last_measurement_never_overwrites_a_cancel(
    client: AsyncClient, app_instance, capture_json_logs
) -> None:
    _, token, job_id, cids = await seed_job(client, app_instance, ["on_pi"])
    capture_json_logs.clear()

    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id).with_for_update())).scalar_one()
        job.status = "cancelled"
        job.finished_at = datetime.now(UTC)
        await db.flush()
        upload = asyncio.create_task(
            client.post(
                f"/api/v1/jobs/{job_id}/candidates/{cids[0]}/measurement",
                json=measurement(),
                headers=auth(token),
            )
        )
        await asyncio.sleep(0.3)
        await db.commit()
    resp = await upload

    assert resp.status_code == 202
    assert (await client.get(f"/api/v1/jobs/{job_id}")).json()["status"] == "cancelled"
    assert capture_json_logs.events("job_finished") == []


@pytest.mark.asyncio
async def test_k1_cancel_pending_job(client: AsyncClient, app_instance, capture_json_logs) -> None:
    _, _, job_id, _ = await seed_job(client, app_instance, ["unbuilt"] * 5, status="pending")
    capture_json_logs.clear()

    resp = await client.post(f"/api/v1/jobs/{job_id}/cancel")

    assert resp.json() == {"id": job_id, "status": "cancelled"}
    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["status"] == "cancelled"
    assert detail["progress_label"] == "cancelled by user"
    assert len(capture_json_logs.events("job_finished")) == 1


@pytest.mark.asyncio
async def test_k2_cancel_waiting_job_keeps_completed_downloads(client: AsyncClient, app_instance) -> None:
    _, _, job_id, _ = await seed_job(client, app_instance, ["completed", "waiting"])

    assert (await client.post(f"/api/v1/jobs/{job_id}/cancel")).status_code == 200

    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["status"] == "cancelled"
    assert detail["progress_label"] == "cancelled by user"
    download = await client.get(detail["candidates"][0]["download_url"])
    assert download.status_code == 200
    assert download.content == b"model"


@pytest.mark.asyncio
async def test_k3_other_users_cancel_returns_404(client: AsyncClient, app_instance) -> None:
    _, _, job_id, _ = await seed_job(client, app_instance, ["waiting"])
    set_auth_user(app_instance, "bob")

    assert (await client.post(f"/api/v1/jobs/{job_id}/cancel")).status_code == 404
