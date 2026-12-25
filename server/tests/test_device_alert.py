"""The job page says when the Pi has gone silent; it never changes the job (A1-A8)."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import Device, Job, JobCandidate
from app.routes.jobs import compute_device_alert
from tests.job_seed import seed_job

NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)


def _minutes_ago(minutes: int) -> datetime:
    return NOW - timedelta(minutes=minutes)


def _on_pi(started_minutes_ago: int, job_id: int = 1) -> JobCandidate:
    return JobCandidate(
        job_id=job_id,
        recipe="fp32",
        status="running",
        artifact_path="/tmp/fp32.onnx",
        benchmark_started_at=_minutes_ago(started_minutes_ago),
    )


def _waiting() -> JobCandidate:
    return JobCandidate(job_id=1, recipe="fp32", status="pending", artifact_path="/tmp/fp32.onnx")


def test_a1_benchmark_silent_threshold() -> None:
    job = Job(status="running")

    assert compute_device_alert(NOW, job, [_on_pi(19)], _minutes_ago(19), []) is None
    assert compute_device_alert(NOW, job, [_on_pi(21)], _minutes_ago(21), []) == {
        "kind": "benchmark_silent",
        "silent_for_s": 21 * 60,
    }


def test_a2_device_offline_threshold_and_never_seen() -> None:
    job = Job(status="running")

    assert compute_device_alert(NOW, job, [_waiting()], _minutes_ago(2), []) is None
    assert compute_device_alert(NOW, job, [_waiting()], _minutes_ago(4), []) == {
        "kind": "device_offline",
        "silent_for_s": 4 * 60,
    }
    assert compute_device_alert(NOW, job, [_waiting()], None, []) == {
        "kind": "device_offline",
        "silent_for_s": None,
    }


def test_a3_pi_busy_with_another_job_is_not_offline() -> None:
    job = Job(status="running")

    assert compute_device_alert(NOW, job, [_waiting()], _minutes_ago(10), [_on_pi(10, job_id=2)]) is None


@pytest.mark.asyncio
async def test_a3_pi_busy_with_a_cancelled_job_is_not_offline(client: AsyncClient, app_instance) -> None:
    device_id, token, job_id, _ = await seed_job(client, app_instance, ["waiting"])
    await seed_job(client, app_instance, ["on_pi"], status="cancelled", device=(device_id, token))
    async with app_instance.state.session_maker() as db:
        device = (await db.execute(select(Device).where(Device.id == device_id))).scalar_one()
        device.last_seen_at = datetime.now(UTC) - timedelta(minutes=10)
        await db.commit()

    assert (await client.get(f"/api/v1/jobs/{job_id}")).json()["device_alert"] is None


def test_a4_another_benchmark_over_the_limit_means_offline() -> None:
    job = Job(status="running")

    assert compute_device_alert(NOW, job, [_waiting()], _minutes_ago(25), [_on_pi(25, job_id=2)]) == {
        "kind": "device_offline",
        "silent_for_s": 25 * 60,
    }


def test_a5_nothing_ready_for_the_pi_never_alerts() -> None:
    unbuilt = JobCandidate(job_id=1, recipe="fp32", status="pending", artifact_path=None)

    assert compute_device_alert(NOW, Job(status="running"), [unbuilt], _minutes_ago(300), []) is None


@pytest.mark.parametrize("status", ["pending", "succeeded", "no_fit", "failed", "cancelled"])
def test_a6_only_running_jobs_alert(status: str) -> None:
    assert compute_device_alert(NOW, Job(status=status), [_waiting()], None, []) is None


@pytest.mark.asyncio
async def test_a7_job_page_alerts_using_the_configured_limit_and_changes_nothing(
    client: AsyncClient, app_instance
) -> None:
    device_id, _, job_id, cids = await seed_job(client, app_instance, ["waiting"])
    last_seen = datetime.now(UTC) - timedelta(minutes=2)
    async with app_instance.state.session_maker() as db:
        device = (await db.execute(select(Device).where(Device.id == device_id))).scalar_one()
        device.last_seen_at = last_seen
        await db.commit()
    assert (await client.get(f"/api/v1/jobs/{job_id}")).json()["device_alert"] is None

    app_instance.state.settings = replace(app_instance.state.settings, device_offline_after_min=1)
    body = (await client.get(f"/api/v1/jobs/{job_id}")).json()

    assert body["device_alert"]["kind"] == "device_offline"
    assert body["device_alert"]["silent_for_s"] >= 120
    async with app_instance.state.session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        cand = (await db.execute(select(JobCandidate).where(JobCandidate.id == cids[0]))).scalar_one()
        device = (await db.execute(select(Device).where(Device.id == device_id))).scalar_one()
    assert (job.status, cand.status, device.last_seen_at) == ("running", "pending", last_seen)


def test_a7_alert_limits_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EDGEMASON_BENCHMARK_SILENT_AFTER_MIN", "45")
    monkeypatch.setenv("EDGEMASON_DEVICE_OFFLINE_AFTER_MIN", "7")

    settings = get_settings()

    assert (settings.benchmark_silent_after_min, settings.device_offline_after_min) == (45, 7)


@pytest.mark.asyncio
async def test_a8_no_awaiting_note_on_a_cancelled_job(client: AsyncClient, app_instance) -> None:
    _, _, job_id, _ = await seed_job(client, app_instance, ["waiting"], status="cancelled")

    assert (await client.get(f"/api/v1/jobs/{job_id}")).json()["note"] is None
