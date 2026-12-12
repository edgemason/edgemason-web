from httpx import AsyncClient
import pytest

from app.auth.upsert import upsert_user
from app.models import Device, Job, JobCandidate
from tests.conftest import set_auth_user
from app.optimizer.quantize import MENU
from app.optimizer.runner import PROGRESS_STAGES_BEFORE_CANDIDATES
from app.optimizer.rank import select_winner
from app.routes.jobs import AWAITING_DEVICE_NOTE
from app.security import hash_device_token


async def _seed_job(app_instance, handle: str, status: str, cand_statuses: dict[str, str]) -> int:
    """Insert a user, a device and a job whose candidates have the given statuses."""
    async with app_instance.state.session_maker() as session:
        user = await upsert_user(
            session,
            clerk_user_id=f"user_{handle}",
            email=f"{handle}@example.com",
            email_verified=True,
        )
        device = Device(
            owner_id=user.id,
            name="seed-device",
            device_token_hash=hash_device_token("tk_seed_" + handle),
        )
        session.add(device)
        await session.flush()
        job = Job(
            owner_id=user.id,
            device_id=device.id,
            model_path="m.onnx",
            limit_latency_ms=20,
            limit_memory_mb=512,
            limit_accuracy_drop=0.05,
            status=status,
            progress_current=PROGRESS_STAGES_BEFORE_CANDIDATES + len(MENU),
            progress_total=PROGRESS_STAGES_BEFORE_CANDIDATES + len(MENU),
            progress_label="completed",
        )
        session.add(job)
        await session.flush()
        for recipe, cand_status in cand_statuses.items():
            session.add(
                JobCandidate(
                    job_id=job.id,
                    recipe=recipe,
                    status=cand_status,
                    latency_p50_ms=30.0 if cand_status == "completed" else None,
                    memory_peak_mb=150.0 if cand_status == "completed" else None,
                    accuracy_drop=0.0 if cand_status == "completed" else None,
                )
            )
        await session.commit()
        return job.id


def test_progress_total_is_steps_not_fixed_eight() -> None:
    # 3 stages before candidates + one step per recipe in the menu.
    assert PROGRESS_STAGES_BEFORE_CANDIDATES + len(MENU) == 8
    assert PROGRESS_STAGES_BEFORE_CANDIDATES == 3


def test_terminal_states_fill_progress_bar() -> None:
    from app.models import Job as JobModel, JobCandidate as CandModel

    def _job(total: int) -> JobModel:
        return JobModel(
            id=1, owner_id=1, device_id=1, model_path="m.onnx",
            limit_latency_ms=10, limit_memory_mb=500, limit_accuracy_drop=0.05,
            status="running", progress_current=2, progress_total=total,
        )

    # no_fit
    job = _job(8)
    select_winner(job, [CandModel(id=1, job_id=1, recipe="fp32", status="completed",
                                  latency_p50_ms=50.0, memory_peak_mb=100.0, accuracy_drop=0.0)])
    assert job.status == "no_fit"
    assert job.progress_current == job.progress_total == 8

    # failed
    job = _job(8)
    select_winner(job, [CandModel(id=1, job_id=1, recipe="fp32", status="failed")])
    assert job.status == "failed"
    assert job.progress_current == job.progress_total == 8


@pytest.mark.asyncio
async def test_note_hidden_once_no_candidate_is_waiting(client: AsyncClient, app_instance) -> None:
    all_done = {recipe: "completed" for recipe in MENU}
    job_id = await _seed_job(app_instance, "carol", "no_fit", all_done)
    set_auth_user(app_instance, "carol")

    api = await client.get(f"/api/v1/jobs/{job_id}")
    assert api.status_code == 200
    assert api.json()["note"] is None

    page = await client.get(f"/jobs/{job_id}")
    assert page.status_code == 200
    assert AWAITING_DEVICE_NOTE not in page.text
    assert f"Step 8 of 8" in page.text


@pytest.mark.asyncio
async def test_note_shown_while_a_candidate_is_waiting(client: AsyncClient, app_instance) -> None:
    statuses = {recipe: "completed" for recipe in MENU}
    statuses[MENU[-1]] = "pending"
    job_id = await _seed_job(app_instance, "dave", "running", statuses)
    set_auth_user(app_instance, "dave")

    api = await client.get(f"/api/v1/jobs/{job_id}")
    assert api.json()["note"] == AWAITING_DEVICE_NOTE

    page = await client.get(f"/jobs/{job_id}")
    assert AWAITING_DEVICE_NOTE in page.text
