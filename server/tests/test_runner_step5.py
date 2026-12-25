"""F1 for the server-side build, which still runs until the worker is removed."""

from datetime import UTC, datetime
from pathlib import Path

from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.models import JobCandidate
from app.optimizer import runner as runner_mod
from tests.conftest import pair_device

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


@pytest.mark.asyncio
async def test_step5_does_not_close_job_while_candidate_running_on_pi(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    device_id, _ = await pair_device(client, "alice")
    model = await client.post(
        "/api/v1/uploads/model",
        files={"file": ("toy_cifar.onnx", (FIXTURES_DIR / "toy_cifar.onnx").read_bytes(), "application/octet-stream")},
    )
    dataset = await client.post(
        "/api/v1/uploads/dataset",
        files={"file": ("toy_dataset.zip", (FIXTURES_DIR / "toy_dataset.zip").read_bytes(), "application/zip")},
    )
    job_id = (
        await client.post(
            "/api/v1/jobs",
            json={
                "device_id": device_id,
                "model_upload_id": model.json()["upload_id"],
                "dataset_upload_id": dataset.json()["upload_id"],
                "limit_latency_ms": 50,
                "limit_memory_mb": 500,
                "limit_accuracy_drop": 0.05,
            },
        )
    ).json()["job_id"]
    original_build = runner_mod.build_candidate

    def _build_fp32_only(recipe, *args, **kwargs):
        if recipe != "fp32":
            raise RuntimeError("not built")
        return original_build(recipe, *args, **kwargs)

    original_is_cancelled = runner_mod._is_cancelled

    async def _pi_takes_fp32(session_maker, jid):
        result = await original_is_cancelled(session_maker, jid)
        async with session_maker() as db:
            fp32 = (
                await db.execute(
                    select(JobCandidate).where(JobCandidate.job_id == jid, JobCandidate.recipe == "fp32")
                )
            ).scalar_one()
            if fp32.artifact_path is not None:
                fp32.status = "running"
                fp32.benchmark_started_at = datetime.now(UTC)
                await db.commit()
        return result

    monkeypatch.setattr(runner_mod, "build_candidate", _build_fp32_only)
    monkeypatch.setattr(runner_mod, "_is_cancelled", _pi_takes_fp32)

    await runner_mod.run_job(job_id, app_instance.state.session_maker, app_instance.state.settings.artifact_dir)

    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["status"] == "running"
    assert detail["winner_candidate_id"] is None
