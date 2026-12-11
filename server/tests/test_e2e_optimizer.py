from pathlib import Path

from httpx import AsyncClient
import onnx
import pytest

from app.optimizer.runner import run_job
from tests.conftest import pair_device

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


@pytest.mark.asyncio
async def test_e2e_optimizer_happy_path(client: AsyncClient, app_instance) -> None:
    device_id, _ = await pair_device(client, "alice")

    m_resp = await client.post(
        "/api/v1/uploads/model",
        files={"file": ("toy_cifar.onnx", (FIXTURES_DIR / "toy_cifar.onnx").read_bytes(), "application/octet-stream")},
        headers={"X-Dev-User": "alice"},
    )
    assert m_resp.status_code == 200
    model_upload_id = m_resp.json()["upload_id"]

    d_resp = await client.post(
        "/api/v1/uploads/dataset",
        files={"file": ("toy_dataset.zip", (FIXTURES_DIR / "toy_dataset.zip").read_bytes(), "application/zip")},
        headers={"X-Dev-User": "alice"},
    )
    assert d_resp.status_code == 200
    dataset_upload_id = d_resp.json()["upload_id"]

    job_resp = await client.post(
        "/api/v1/jobs",
        json={
            "device_id": device_id,
            "model_upload_id": model_upload_id,
            "dataset_upload_id": dataset_upload_id,
            "limit_latency_ms": 20,
            "limit_memory_mb": 500,
            "limit_accuracy_drop": 0.05,
        },
        headers={"X-Dev-User": "alice"},
    )
    assert job_resp.status_code == 201
    job_id = job_resp.json()["job_id"]

    await run_job(job_id, app_instance.state.session_maker, app_instance.state.settings.artifact_dir, await_device=False)

    detail = await client.get(f"/api/v1/jobs/{job_id}", headers={"X-Dev-User": "alice"})
    assert detail.status_code == 200
    body = detail.json()
    assert body["status"] == "succeeded"
    assert body["winner_id"] is None

    completed = [c for c in body["candidates"] if c["status"] == "completed"]
    assert len(completed) >= 3
    for cand in completed:
        assert cand["accuracy"] is not None and cand["accuracy"] > 0.8
        assert cand["latency_p50_ms"] is None
        assert cand["memory_peak_mb"] is None
        dl = await client.get(cand["download_url"], headers={"X-Dev-User": "alice"})
        assert dl.status_code == 200
        loaded = onnx.load_from_string(dl.content)
        assert len(loaded.graph.node) > 0

    # Check UI pages render cleanly
    list_html = await client.get("/jobs?u=alice")
    assert list_html.status_code == 200
    assert f"#{job_id}" in list_html.text

    detail_html = await client.get(f"/jobs/{job_id}?u=alice")
    assert detail_html.status_code == 200
    assert "fp32" in detail_html.text
    assert "int8_full" in detail_html.text
