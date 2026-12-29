"""M1: migration 0010_local_scan up, down, up, on a throwaway database."""

import os
from pathlib import Path
import subprocess
import sys

import pytest
import pytest_asyncio
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import get_settings
from tests.database_guard import app_database_urls, require_test_database

SERVER_DIR = Path(__file__).resolve().parents[1]
REASON = (
    "This test was started before EdgeMason moved preparation to your computer. "
    "Please start a new test."
)


@pytest_asyncio.fixture
async def scratch_db_url():
    url = make_url(get_settings().database_url)
    name = f"{url.database}_m0010"
    admin = create_async_engine(url, isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        yield url.set(database=name).render_as_string(hide_password=False)
    finally:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await admin.dispose()


def _alembic(url: str, *args: str) -> None:
    require_test_database(url, app_database_urls())
    res = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=SERVER_DIR,
        env={**os.environ, "DATABASE_URL": url},
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr


async def _run(url: str, sql: str, params: dict | None = None) -> list:
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            result = await conn.execute(text(sql), params or {})
            return list(result.all()) if result.returns_rows else []
    finally:
        await engine.dispose()


async def _columns(url: str, table: str) -> dict[str, str]:
    rows = await _run(
        url,
        "SELECT column_name, is_nullable FROM information_schema.columns WHERE table_name = :t",
        {"t": table},
    )
    return {r[0]: r[1] for r in rows}


@pytest.mark.asyncio
async def test_m1_migration_up_down_up_fails_active_jobs(scratch_db_url: str) -> None:
    url = scratch_db_url
    _alembic(url, "upgrade", "0009")
    await _run(url, "INSERT INTO users (id, clerk_user_id, email) VALUES (1, 'u1', 'u1@example.com')")
    await _run(
        url,
        "INSERT INTO devices (id, owner_id, name, device_token_hash) VALUES (1, 1, 'pi', '\\x00')",
    )
    for job_id, status in enumerate(
        ("pending", "running", "succeeded", "no_fit", "failed", "cancelled"), start=1
    ):
        await _run(
            url,
            "INSERT INTO jobs (id, owner_id, device_id, model_path, limit_latency_ms, "
            "limit_memory_mb, limit_accuracy_drop, status, failure_reason, finished_at) "
            "VALUES (:id, 1, 1, '/m.onnx', 1, 1, 0.1, :s, "
            "CASE WHEN :s = 'failed' THEN 'old reason' END, "
            "CASE WHEN :s IN ('pending','running') THEN NULL ELSE TIMESTAMPTZ '2026-01-01' END)",
            {"id": job_id, "s": status},
        )
    finished_before = await _run(
        url, "SELECT id, status, failure_reason, finished_at FROM jobs WHERE id > 2 ORDER BY id"
    )

    _alembic(url, "upgrade", "0010_local_scan")

    active = await _run(
        url, "SELECT status, failure_reason, finished_at FROM jobs WHERE id <= 2 ORDER BY id"
    )
    assert [(r[0], r[1]) for r in active] == [("failed", REASON)] * 2
    assert all(r[2] is not None for r in active)
    finished_after = await _run(
        url, "SELECT id, status, failure_reason, finished_at FROM jobs WHERE id > 2 ORDER BY id"
    )
    assert finished_after == finished_before

    jobs = await _columns(url, "jobs")
    assert jobs["model_path"] == "YES"
    for name in ("scan_token_hash", "scan_token_expires_at", "scan_last_seen_at"):
        assert jobs[name] == "YES"
    assert (await _columns(url, "job_candidates"))["retry_count"] == "NO"

    await _run(url, "UPDATE jobs SET model_path = NULL WHERE id = 1")
    _alembic(url, "downgrade", "0009")
    assert (await _run(url, "SELECT model_path FROM jobs WHERE id = 1"))[0][0] == ""
    jobs = await _columns(url, "jobs")
    assert jobs["model_path"] == "NO"
    assert "scan_token_hash" not in jobs
    assert "retry_count" not in await _columns(url, "job_candidates")

    _alembic(url, "upgrade", "0010_local_scan")
    assert (await _columns(url, "jobs"))["model_path"] == "YES"
