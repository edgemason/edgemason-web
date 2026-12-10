from pathlib import Path

from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.models import Job
from app.optimizer.runner import run_job
from tests.conftest import pair_device

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


@pytest.mark.asyncio
async def test_dataset_deleted_and_artifacts_persist(client: AsyncClient, app_instance) -> None:
    device_id, _ = await pair_device(client, "alice")

    m_resp = await client.post(
        "/api/v1/uploads/model",
        files={"file": ("toy_cifar.onnx", (FIXTURES_DIR / "toy_cifar.onnx").read_bytes(), "application/octet-stream")},
        headers={"X-Dev-User": "alice"},
    )
    d_resp = await client.post(
        "/api/v1/uploads/dataset",
        files={"file": ("toy_dataset.zip", (FIXTURES_DIR / "toy_dataset.zip").read_bytes(), "application/zip")},
        headers={"X-Dev-User": "alice"},
    )

    job_id = (
        await client.post(
            "/api/v1/jobs",
            json={
                "device_id": device_id,
                "model_upload_id": m_resp.json()["upload_id"],
                "dataset_upload_id": d_resp.json()["upload_id"],
                "limit_latency_ms": 20,
                "limit_memory_mb": 500,
                "limit_accuracy_drop": 0.05,
            },
            headers={"X-Dev-User": "alice"},
        )
    ).json()["job_id"]

    job_dir = app_instance.state.settings.artifact_dir / str(job_id)
    assert (job_dir / "dataset.zip").exists()

    await run_job(job_id, app_instance.state.session_maker, app_instance.state.settings.artifact_dir, await_device=False)

    assert not (job_dir / "dataset.zip").exists()
    assert (job_dir / "input.onnx").exists()
    assert (job_dir / "fp32.onnx").exists()

    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.dataset_path is None
