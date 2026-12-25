"""Seed a job in any mid-test state, without running the pipeline."""

from datetime import UTC, datetime

from httpx import AsyncClient
from sqlalchemy import select

from app.models import Device, Job, JobCandidate
from tests.conftest import pair_device

RECIPES = ["fp32", "int8_k1", "int8_k2", "int8_k4", "int8_full"]


def measurement(status: str = "completed") -> dict:
    return {
        "status": status,
        "p50_ms": 10.0,
        "p95_ms": 12.0,
        "peak_memory_mb": 100.0,
        "benchmark_runs": 50,
        "warmup_runs": 5,
        "agent_version": "0.1.0",
        "bench_version": "0.3.0",
    }


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def seed_job(
    client: AsyncClient,
    app,
    states: list[str],
    *,
    user: str = "alice",
    status: str = "running",
    device: tuple[int, str] | None = None,
) -> tuple[int, str, int, list[int]]:
    """Create a job with one candidate per state.

    States: "waiting" (file ready for the Pi), "unbuilt" (no file yet), "on_pi",
    "completed" or "skipped". Returns (device_id, device_token, job_id, candidate_ids).
    """
    device_id, token = device or await pair_device(client, user)
    now = datetime.now(UTC)
    async with app.state.session_maker() as db:
        owner_id = (await db.execute(select(Device.owner_id).where(Device.id == device_id))).scalar_one()
        job = Job(
            owner_id=owner_id,
            device_id=device_id,
            limit_latency_ms=50,
            limit_memory_mb=500,
            limit_accuracy_drop=0.05,
            status=status,
            progress_total=8,
        )
        db.add(job)
        await db.flush()
        job_dir = app.state.settings.artifact_dir / str(job.id)
        job_dir.mkdir(parents=True, exist_ok=True)
        (job_dir / "inputs.npy").write_bytes(b"inputs")
        cands = []
        for recipe, state in zip(RECIPES, states):
            cand = JobCandidate(job_id=job.id, recipe=recipe, status="pending")
            if state in ("waiting", "on_pi", "completed"):
                path = job_dir / f"{recipe}.onnx"
                path.write_bytes(b"model")
                cand.artifact_path = str(path)
                cand.accuracy = 0.9
                cand.accuracy_drop = 0.0
            if state == "on_pi":
                cand.status = "running"
                cand.benchmark_started_at = now
            elif state == "completed":
                cand.status = "completed"
                cand.latency_p50_ms = 10.0
                cand.memory_peak_mb = 100.0
                cand.finished_at = now
            elif state == "skipped":
                cand.status = "skipped"
                cand.finished_at = now
            db.add(cand)
            cands.append(cand)
        await db.commit()
        return device_id, token, job.id, [c.id for c in cands]
