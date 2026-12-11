from pathlib import Path

from httpx import AsyncClient
import pytest

from app.optimizer.runner import run_job
from tests.conftest import pair_device

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


@pytest.mark.asyncio
async def test_e2e_measurement_loop_and_winner_ui(client: AsyncClient, app_instance) -> None:
    device_id, token = await pair_device(client, "alice")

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
                "limit_latency_ms": 25,
                "limit_memory_mb": 500,
                "limit_accuracy_drop": 0.05,
            },
            headers={"X-Dev-User": "alice"},
        )
    ).json()["job_id"]

    await run_job(job_id, app_instance.state.session_maker, app_instance.state.settings.artifact_dir, await_device=True)

    # Simulate Pi measurement loop
    inputs_downloaded = False
    measured = 0
    while True:
        w = await client.get(
            f"/api/v1/devices/{device_id}/work",
            headers={"Authorization": f"Bearer {token}"},
        )
        if w.status_code == 204:
            break
        assert w.status_code == 200
        work = w.json()
        if not inputs_downloaded:
            inp_resp = await client.get(work["inputs_url"], headers={"Authorization": f"Bearer {token}"})
            assert inp_resp.status_code == 200
            assert len(inp_resp.content) > 0
            inputs_downloaded = True

        art_resp = await client.get(work["artifact_url"], headers={"Authorization": f"Bearer {token}"})
        assert art_resp.status_code == 200
        assert len(art_resp.content) > 0

        m = await client.post(
            f"/api/v1/jobs/{work['job_id']}/candidates/{work['candidate_id']}/measurement",
            json={
                "status": "completed",
                "p50_ms": 12.5,
                "p95_ms": 15.0,
                "peak_memory_mb": 140.0,
                "benchmark_runs": 100,
                "warmup_runs": 10,
                "agent_version": "0.1.0",
                "bench_version": "0.3.0",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert m.status_code == 202
        measured += 1

    assert measured >= 3
    detail = (await client.get(f"/api/v1/jobs/{job_id}", headers={"X-Dev-User": "alice"})).json()
    assert detail["status"] == "succeeded"
    assert detail["winner_candidate_id"] is not None
    assert detail["winner_recipe"] == "fp32"

    html = (await client.get(f"/jobs/{job_id}?u=alice")).text
    assert "Recommended" in html
    assert "12.5 ms" in html
    assert "140.0 MB" in html
