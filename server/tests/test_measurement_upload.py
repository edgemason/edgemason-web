from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.models import Job, JobCandidate, User
from tests.conftest import pair_device


@pytest.mark.asyncio
async def test_measurement_upload_completed_failed_and_stale(
    client: AsyncClient,
    app_instance,
) -> None:
    dev_id, token = await pair_device(client, "alice")

    async with app_instance.state.session_maker() as db:
        user = (await db.execute(select(User).where(User.clerk_user_id == "user_alice"))).scalar_one()
        job = Job(
            owner_id=user.id,
            device_id=dev_id,
            model_path="x.onnx",
            limit_latency_ms=20,
            limit_memory_mb=500,
            limit_accuracy_drop=0.05,
            status="running",
        )
        db.add(job)
        await db.flush()
        c1 = JobCandidate(job_id=job.id, recipe="fp32", status="running", accuracy=0.95, accuracy_drop=0.0)
        c2 = JobCandidate(job_id=job.id, recipe="int8_k1", status="running", accuracy=0.94, accuracy_drop=0.01)
        db.add_all([c1, c2])
        await db.commit()
        job_id, c1_id, c2_id = job.id, c1.id, c2.id

    r1 = await client.post(
        f"/api/v1/jobs/{job_id}/candidates/{c1_id}/measurement",
        json={
            "status": "completed",
            "p50_ms": 14.2,
            "p95_ms": 16.8,
            "peak_memory_mb": 120.5,
            "benchmark_runs": 100,
            "warmup_runs": 10,
            "agent_version": "0.1.0",
            "bench_version": "0.3.0",
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r1.status_code == 202

    # Stale upload to already completed candidate -> 409
    r_stale = await client.post(
        f"/api/v1/jobs/{job_id}/candidates/{c1_id}/measurement",
        json={"status": "completed", "p50_ms": 10.0, "peak_memory_mb": 100.0},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r_stale.status_code == 409

    # Failed upload on c2
    r2 = await client.post(
        f"/api/v1/jobs/{job_id}/candidates/{c2_id}/measurement",
        json={"status": "failed", "failure_reason": "benchmark_timeout", "detail": "timed out"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r2.status_code == 202

    async with app_instance.state.session_maker() as db:
        row1 = (await db.execute(select(JobCandidate).where(JobCandidate.id == c1_id))).scalar_one()
        assert row1.latency_p50_ms == 14.2
        assert row1.memory_peak_mb == 120.5
        assert row1.benchmark_runs == 100
        row2 = (await db.execute(select(JobCandidate).where(JobCandidate.id == c2_id))).scalar_one()
        assert row2.status == "failed"
        assert row2.failure_reason == "benchmark_timeout"
