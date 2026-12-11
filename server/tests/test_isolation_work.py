from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.models import Job, JobCandidate, User
from tests.conftest import pair_device


@pytest.mark.asyncio
async def test_device_isolation_on_work_endpoints(client: AsyncClient, app_instance) -> None:
    _, tok_a = await pair_device(client, "alice")
    dev_b, _ = await pair_device(client, "bob")

    async with app_instance.state.session_maker() as db:
        bob = (await db.execute(select(User).where(User.clerk_user_id == "user_bob"))).scalar_one()
        job = Job(
            owner_id=bob.id,
            device_id=dev_b,
            model_path="x.onnx",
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
            status="running",
            artifact_path="x.onnx",
        )
        db.add(cand)
        await db.commit()
        job_id, cand_id = job.id, cand.id

    assert (
        await client.get(f"/api/v1/devices/{dev_b}/work", headers={"Authorization": f"Bearer {tok_a}"})
    ).status_code == 401
    assert (
        await client.get(f"/api/v1/jobs/{job_id}/inputs", headers={"Authorization": f"Bearer {tok_a}"})
    ).status_code == 401
    assert (
        await client.get(
            f"/api/v1/jobs/{job_id}/candidates/{cand_id}/artifact",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
    ).status_code == 401
    assert (
        await client.post(
            f"/api/v1/jobs/{job_id}/candidates/{cand_id}/measurement",
            json={"status": "completed", "p50_ms": 10.0, "peak_memory_mb": 100.0},
            headers={"Authorization": f"Bearer {tok_a}"},
        )
    ).status_code == 401
