from pathlib import Path

from httpx import AsyncClient
import pytest

from app.optimizer.runner import run_job
from tests.conftest import pair_device

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


@pytest.mark.asyncio
async def test_cross_user_job_isolation_returns_404(client: AsyncClient, app_instance) -> None:
    bob_device_id, _ = await pair_device(client, "bob")

    m_resp = await client.post(
        "/api/v1/uploads/model",
        files={"file": ("toy_cifar.onnx", (FIXTURES_DIR / "toy_cifar.onnx").read_bytes(), "application/octet-stream")},
        headers={"X-Dev-User": "bob"},
    )
    d_resp = await client.post(
        "/api/v1/uploads/dataset",
        files={"file": ("toy_dataset.zip", (FIXTURES_DIR / "toy_dataset.zip").read_bytes(), "application/zip")},
        headers={"X-Dev-User": "bob"},
    )

    job_id = (
        await client.post(
            "/api/v1/jobs",
            json={
                "device_id": bob_device_id,
                "model_upload_id": m_resp.json()["upload_id"],
                "dataset_upload_id": d_resp.json()["upload_id"],
                "limit_latency_ms": 20,
                "limit_memory_mb": 500,
                "limit_accuracy_drop": 0.05,
            },
            headers={"X-Dev-User": "bob"},
        )
    ).json()["job_id"]

    await run_job(job_id, app_instance.state.session_maker, app_instance.state.settings.artifact_dir, await_device=False)

    bob_detail = (await client.get(f"/api/v1/jobs/{job_id}", headers={"X-Dev-User": "bob"})).json()
    cand_id = next(c["id"] for c in bob_detail["candidates"] if c["status"] == "completed")

    assert (await client.get(f"/api/v1/jobs/{job_id}", headers={"X-Dev-User": "alice"})).status_code == 404
    assert (await client.post(f"/api/v1/jobs/{job_id}/cancel", headers={"X-Dev-User": "alice"})).status_code == 404
    assert (
        await client.get(
            f"/api/v1/jobs/{job_id}/candidates/{cand_id}/download",
            headers={"X-Dev-User": "alice"},
        )
    ).status_code == 404
