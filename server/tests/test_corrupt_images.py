import io
from pathlib import Path
import zipfile

from httpx import AsyncClient
import pytest

from app.optimizer.runner import run_job
from tests.conftest import pair_device

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def _mutate_zip(base_zip: Path, replace_entry: str, new_bytes: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(base_zip, "r") as zin, zipfile.ZipFile(out, "w") as zout:
        for info in zin.infolist():
            data = new_bytes if info.filename == replace_entry else zin.read(info)
            zout.writestr(info, data)
    return out.getvalue()


@pytest.mark.asyncio
async def test_corrupt_calibration_image_aborts_job(client: AsyncClient, app_instance) -> None:
    device_id, _ = await pair_device(client, "alice")
    corrupt_zip = _mutate_zip(FIXTURES_DIR / "toy_dataset.zip", "calibration/cats/cal_cat_000.png", b"not-a-png")

    m_resp = await client.post(
        "/api/v1/uploads/model",
        files={"file": ("toy_cifar.onnx", (FIXTURES_DIR / "toy_cifar.onnx").read_bytes(), "application/octet-stream")},
        headers={"X-Dev-User": "alice"},
    )
    d_resp = await client.post(
        "/api/v1/uploads/dataset",
        files={"file": ("corrupt_cal.zip", corrupt_zip, "application/zip")},
        headers={"X-Dev-User": "alice"},
    )
    assert d_resp.status_code == 200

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

    await run_job(job_id, app_instance.state.session_maker, app_instance.state.settings.artifact_dir, await_device=False)

    detail = (await client.get(f"/api/v1/jobs/{job_id}", headers={"X-Dev-User": "alice"})).json()
    assert detail["status"] == "failed"
    assert "calibration/cats/cal_cat_000.png" in detail["failure_reason"]


@pytest.mark.asyncio
async def test_corrupt_eval_image_is_skipped_and_job_succeeds(client: AsyncClient, app_instance) -> None:
    device_id, _ = await pair_device(client, "alice")
    corrupt_zip = _mutate_zip(FIXTURES_DIR / "toy_dataset.zip", "eval/dogs/eval_dog_000.png", b"not-a-png")

    m_resp = await client.post(
        "/api/v1/uploads/model",
        files={"file": ("toy_cifar.onnx", (FIXTURES_DIR / "toy_cifar.onnx").read_bytes(), "application/octet-stream")},
        headers={"X-Dev-User": "alice"},
    )
    d_resp = await client.post(
        "/api/v1/uploads/dataset",
        files={"file": ("corrupt_eval.zip", corrupt_zip, "application/zip")},
        headers={"X-Dev-User": "alice"},
    )
    assert d_resp.status_code == 200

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

    await run_job(job_id, app_instance.state.session_maker, app_instance.state.settings.artifact_dir, await_device=False)

    detail = (await client.get(f"/api/v1/jobs/{job_id}", headers={"X-Dev-User": "alice"})).json()
    assert detail["status"] == "succeeded"
    assert "skipped" in detail["progress_label"]
