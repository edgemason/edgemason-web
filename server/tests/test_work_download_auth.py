from pathlib import Path

from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.models import Job, JobCandidate, User
from app.storage import inputs_key
from tests.conftest import pair_device
from tests.job_seed import put_file


@pytest.mark.asyncio
async def test_work_download_auth(client: AsyncClient, app_instance) -> None:
    dev_a, tok_a = await pair_device(client, "alice")
    _, tok_b = await pair_device(client, "bob")

    async with app_instance.state.session_maker() as db:
        user_a = (await db.execute(select(User).where(User.clerk_user_id == "user_alice"))).scalar_one()
        job = Job(
            owner_id=user_a.id,
            device_id=dev_a,
            model_path="x.onnx",
            limit_latency_ms=20,
            limit_memory_mb=500,
            limit_accuracy_drop=0.05,
            status="running",
        )
        db.add(job)
        await db.flush()

        job_dir = app_instance.state.settings.artifact_dir / str(job.id)
        job_dir.mkdir(parents=True, exist_ok=True)
        art_path = job_dir / "fp32.onnx"
        art_path.write_bytes(b"onnx-bytes")
        await db.refresh(job)
        await put_file(app_instance, inputs_key(job), b"images")

        cand = JobCandidate(
            job_id=job.id,
            recipe="fp32",
            status="running",
            artifact_path=str(art_path),
        )
        db.add(cand)
        await db.commit()
        job_id, cand_id = job.id, cand.id

    assert (
        await client.get(
            f"/api/v1/jobs/{job_id}/candidates/{cand_id}/artifact",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
    ).status_code == 200
    assert (
        await client.get(
            f"/api/v1/jobs/{job_id}/inputs",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
    ).status_code == 200

    assert (
        await client.get(
            f"/api/v1/jobs/{job_id}/candidates/{cand_id}/artifact",
            headers={"Authorization": f"Bearer {tok_b}"},
        )
    ).status_code == 401
    assert (
        await client.get(
            f"/api/v1/jobs/{job_id}/inputs",
            headers={"Authorization": f"Bearer {tok_b}"},
        )
    ).status_code == 401
