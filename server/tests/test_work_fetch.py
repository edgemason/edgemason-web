from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.models import Device, Job, JobCandidate, User
from tests.conftest import pair_device


@pytest.mark.asyncio
async def test_work_fetch_204_then_200_and_last_seen_bumped(
    client: AsyncClient,
    app_instance,
) -> None:
    device_id, token = await pair_device(client, "alice")

    # Poll with no pending work -> 204 and last_seen_at set
    r1 = await client.get(
        f"/api/v1/devices/{device_id}/work",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r1.status_code == 204

    async with app_instance.state.session_maker() as db:
        dev = (await db.execute(select(Device).where(Device.id == device_id))).scalar_one()
        assert dev.last_seen_at is not None
        first_seen = dev.last_seen_at

        user = (await db.execute(select(User).where(User.clerk_user_id == "user_alice"))).scalar_one()
        job = Job(
            owner_id=user.id,
            device_id=device_id,
            model_path="artifacts/1/input.onnx",
            limit_latency_ms=20,
            limit_memory_mb=500,
            limit_accuracy_drop=0.05,
            status="running",
        )
        db.add(job)
        await db.flush()
        cand = JobCandidate(
            job_id=job.id,
            recipe="fp32",
            status="pending",
            artifact_path="artifacts/1/fp32.onnx",
            accuracy=0.95,
            accuracy_drop=0.0,
        )
        db.add(cand)
        await db.commit()
        job_id = job.id
        cand_id = cand.id

    r2 = await client.get(
        f"/api/v1/devices/{device_id}/work",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r2.status_code == 200
    body = r2.json()
    assert body["job_id"] == job_id
    assert body["candidate_id"] == cand_id
    assert body["recipe"] == "fp32"
    assert body["artifact_url"] == f"/api/v1/jobs/{job_id}/candidates/{cand_id}/artifact"
    assert body["inputs_url"] == f"/api/v1/jobs/{job_id}/inputs"
    assert body["timeout_s"] == 600

    async with app_instance.state.session_maker() as db:
        dev = (await db.execute(select(Device).where(Device.id == device_id))).scalar_one()
        assert dev.last_seen_at >= first_seen
        c = (await db.execute(select(JobCandidate).where(JobCandidate.id == cand_id))).scalar_one()
        assert c.status == "running"
        assert c.benchmark_started_at is not None
