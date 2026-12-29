"""V1: where the computer's part of a test is, as the job page sees it."""

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
import pytest
from sqlalchemy import text, update

from app.models import Job, JobCandidate
from app.routes.jobs import compute_scan_state
from tests.job_seed import seed_job

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
PAST, FUTURE = NOW - timedelta(seconds=1), NOW + timedelta(hours=1)


def _state(*, status="running", expires=FUTURE, seen_ago=None, candidates=None) -> dict | None:
    job = Job(
        status=status,
        scan_token_expires_at=expires,
        scan_last_seen_at=None if seen_ago is None else NOW - seen_ago,
    )
    cands = candidates or [JobCandidate(status="pending", artifact_path=None)]
    return compute_scan_state(NOW, job, cands, silent_after_s=300)


@pytest.mark.parametrize("status", ["succeeded", "no_fit", "failed", "cancelled"])
def test_a_finished_job_has_no_scan_state(status: str) -> None:
    assert _state(status=status) is None


def test_complete_when_every_candidate_has_a_file_or_is_finished() -> None:
    cands = [
        JobCandidate(status="pending", artifact_path="a.onnx"),
        JobCandidate(status="running", artifact_path="b.onnx"),
        JobCandidate(status="skipped", artifact_path=None),
        JobCandidate(status="failed", artifact_path=None),
    ]
    # Comes first: an expired link and a silent computer no longer matter.
    assert _state(candidates=cands, expires=PAST, seen_ago=timedelta(hours=2)) == {"state": "complete"}


@pytest.mark.parametrize("status", ["pending", "running"])
def test_link_expired_comes_before_not_started_and_silent(status: str) -> None:
    assert _state(status=status, expires=PAST, seen_ago=timedelta(hours=2)) == {"state": "link_expired"}


@pytest.mark.parametrize("expires", [None, FUTURE])
def test_not_started_while_the_job_is_pending(expires) -> None:
    assert _state(status="pending", expires=expires, seen_ago=timedelta(hours=2)) == {"state": "not_started"}


def test_in_progress_while_the_computer_checks_in() -> None:
    assert _state(seen_ago=timedelta(minutes=4)) == {"state": "in_progress"}
    assert _state(seen_ago=timedelta(minutes=5)) == {"state": "in_progress"}


def test_silent_after_five_minutes_without_a_check_in() -> None:
    assert _state(seen_ago=timedelta(minutes=6)) == {"state": "silent", "silent_for_s": 360}


@pytest.mark.asyncio
async def test_job_page_shows_the_state_and_reading_it_changes_nothing(
    client: AsyncClient, app_instance
) -> None:
    _, _, job_id, _ = await seed_job(client, app_instance, ["waiting", "unbuilt"])
    async with app_instance.state.session_maker() as db:
        await db.execute(update(Job).values(scan_last_seen_at=datetime.now(UTC) - timedelta(minutes=6)))
        await db.commit()

    async def _rows() -> list[str]:
        async with app_instance.state.session_maker() as db:
            return list((await db.execute(text(
                "SELECT jobs::text FROM jobs UNION ALL "
                "SELECT (job_candidates::text) FROM job_candidates ORDER BY 1"
            ))).scalars())

    before = await _rows()
    scan = (await client.get(f"/api/v1/jobs/{job_id}")).json()["scan"]

    assert scan["state"] == "silent"
    assert 360 <= scan["silent_for_s"] < 420
    assert await _rows() == before


@pytest.mark.asyncio
async def test_silent_threshold_is_a_setting(client: AsyncClient, app_instance, monkeypatch) -> None:
    from dataclasses import replace

    from app.config import get_settings

    monkeypatch.setenv("EDGEMASON_SCAN_SILENT_AFTER_MIN", "10")
    assert get_settings().scan_silent_after_min == 10

    _, _, job_id, _ = await seed_job(client, app_instance, ["unbuilt"])
    async with app_instance.state.session_maker() as db:
        await db.execute(update(Job).values(scan_last_seen_at=datetime.now(UTC) - timedelta(minutes=6)))
        await db.commit()
    app_instance.state.settings = replace(app_instance.state.settings, scan_silent_after_min=10)

    assert (await client.get(f"/api/v1/jobs/{job_id}")).json()["scan"] == {"state": "in_progress"}
