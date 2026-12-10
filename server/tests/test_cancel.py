import asyncio
from pathlib import Path

from httpx import AsyncClient
import pytest

from app.optimizer.runner import run_job
from tests.conftest import pair_device

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


@pytest.mark.asyncio
async def test_cancel_running_job_stops_before_next_candidate(
    client: AsyncClient,
    app_instance,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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

    # Intercept build_candidate on int8_k1 so we cancel mid-job deterministically.
    from app.optimizer import runner as runner_mod

    orig_build = runner_mod.build_candidate
    entered_k1 = asyncio.Event()
    loop = asyncio.get_running_loop()

    def slow_build(recipe, *args, **kwargs):
        if recipe == "int8_k1":
            loop.call_soon_threadsafe(entered_k1.set)
            import time

            time.sleep(0.3)
        return orig_build(recipe, *args, **kwargs)

    monkeypatch.setattr(runner_mod, "build_candidate", slow_build)

    task = asyncio.create_task(
        run_job(job_id, app_instance.state.session_maker, app_instance.state.settings.artifact_dir, await_device=False)
    )
    await entered_k1.wait()

    cancel_resp = await client.post(
        f"/api/v1/jobs/{job_id}/cancel",
        headers={"X-Dev-User": "alice"},
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"

    await task

    detail = (await client.get(f"/api/v1/jobs/{job_id}", headers={"X-Dev-User": "alice"})).json()
    assert detail["status"] == "cancelled"
    by_recipe = {c["recipe"]: c for c in detail["candidates"]}
    assert by_recipe["fp32"]["status"] == "completed"
    assert by_recipe["int8_k1"]["failure_reason"] == "cancelled_by_user"
    assert by_recipe["int8_full"]["status"] == "pending"
