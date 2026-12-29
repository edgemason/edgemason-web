"""The tests empty the configured database, so they refuse to run anywhere but
on this machine and never use cloud storage (spec P11 D8)."""

import os
from pathlib import Path
import subprocess
import sys

import pytest

from tests.local_only import NotLocalDatabase, require_local_database
from tests.test_migration_0010 import _alembic

SERVER_DIR = Path(__file__).resolve().parents[1]
# .invalid can never resolve, so nothing here can reach a real server.
REMOTE_URL = "postgresql+asyncpg://someone:hunter2@db.invalid:5432/prod"


def _pytest(target: str, **env: str) -> subprocess.CompletedProcess[str]:
    """A separate test run, as a user with those settings would get it."""
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", target],
        cwd=SERVER_DIR,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def test_a_remote_database_stops_the_run_before_it_is_reached() -> None:
    res = _pytest("tests/test_health.py", DATABASE_URL=REMOTE_URL)
    out = res.stdout + res.stderr

    assert res.returncode != 0
    assert "db.invalid is not on this machine" in out
    assert "DATABASE_URL=postgresql+asyncpg://edgemason:edgemason@localhost:5433/edgemason" in out
    assert "hunter2" not in out
    # No test ran, and nothing tried to look the host up.
    assert "passed" not in out and "gaierror" not in out


def test_the_run_uses_local_storage_only() -> None:
    assert os.environ["STORAGE_BACKEND"] == "local"
    assert [name for name in os.environ if name.startswith("EDGEMASON_S3_")] == []


def test_s3_settings_from_outside_are_ignored() -> None:
    res = _pytest(
        "tests/test_local_only.py::test_the_run_uses_local_storage_only",
        STORAGE_BACKEND="s3",
        EDGEMASON_S3_ENDPOINT_URL="https://s3.invalid",
        EDGEMASON_S3_BUCKET="real-bucket",
        EDGEMASON_S3_ACCESS_KEY_ID="key",
        EDGEMASON_S3_SECRET_ACCESS_KEY="secret",
    )

    assert res.returncode == 0, res.stdout + res.stderr


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+asyncpg://u:p@localhost:5433/edgemason",
        "postgresql+asyncpg://u:p@127.0.0.1:5432/edgemason",
        "postgresql+asyncpg://u:p@[::1]/edgemason",
    ],
)
def test_a_database_on_this_machine_is_accepted(url: str) -> None:
    require_local_database(url)


@pytest.mark.parametrize(
    "url",
    [
        REMOTE_URL,
        "postgresql+asyncpg://u:hunter2@localhost.db.invalid/prod",
        "postgresql+asyncpg://u:hunter2@localhost/prod?host=db.invalid",
        "postgresql+asyncpg://u:hunter2@localhost/prod?dsn=postgresql://db.invalid/prod",
        # No host: the driver would take one from PGHOST.
        "postgresql+asyncpg:///prod",
        "hunter2 is not an address",
    ],
)
def test_any_other_database_is_refused_without_showing_the_password(url: str) -> None:
    with pytest.raises(NotLocalDatabase) as refusal:
        require_local_database(url)
    assert "hunter2" not in str(refusal.value)


def test_migrations_run_from_the_tests_refuse_a_remote_database() -> None:
    with pytest.raises(NotLocalDatabase):
        _alembic(REMOTE_URL, "upgrade", "head")
