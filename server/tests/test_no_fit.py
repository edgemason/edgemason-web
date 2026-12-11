from pathlib import Path

from httpx import AsyncClient
import pytest

from app.optimizer.runner import run_job
from tests.conftest import pair_device

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


@pytest.mark.asyncio
async def test_no_fit_preserves_candidates_and_notes_limit(client: AsyncClient, app_instance) -> None:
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

    job_resp = await client.post(
        "/api/v1/jobs",
        json={
            "device_id": device_id,
            "model_upload_id": m_resp.json()["upload_id"],
            "dataset_upload_id": d_resp.json()["upload_id"],
            "limit_latency_ms": 20,
            "limit_memory_mb": 500,
            "limit_accuracy_drop": -0.01,
        },
        headers={"X-Dev-User": "alice"},
    )
    assert job_resp.status_code == 201
    job_id = job_resp.json()["job_id"]

    await run_job(job_id, app_instance.state.session_maker, app_instance.state.settings.artifact_dir, await_device=False)

    detail = (await client.get(f"/api/v1/jobs/{job_id}", headers={"X-Dev-User": "alice"})).json()
    assert detail["status"] == "no_fit"
    assert "limit_accuracy_drop" in detail["progress_label"]
    completed = [c for c in detail["candidates"] if c["status"] == "completed"]
    assert len(completed) >= 3
