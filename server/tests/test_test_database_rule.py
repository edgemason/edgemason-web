"""The tests empty the database they are given. It comes from TEST_DATABASE_URL only,
never from the app's DATABASE_URL, and they never use cloud storage."""

import os
from pathlib import Path
import subprocess
import sys

import pytest

from tests.database_guard import NoTestDatabase, choose_test_database, require_test_database
from tests.test_migration_0010 import _alembic

SERVER_DIR = Path(__file__).resolve().parents[1]
# .invalid can never resolve, so nothing here can reach a real server.
APP_URL = "postgresql+asyncpg://someone:hunter2@ep-app.db.invalid:5432/prod"
BRANCH_URL = "postgresql+asyncpg://someone:hunter2@ep-branch.db.invalid:5432/prod"
LOCAL_URL = "postgresql+asyncpg://u:p@localhost:5433/edgemason"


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


def test_an_empty_setting_stops_the_run_and_the_app_database_is_not_used() -> None:
    res = _pytest("tests/test_health.py", TEST_DATABASE_URL="", DATABASE_URL=APP_URL)
    out = res.stdout + res.stderr

    assert res.returncode != 0
    assert "TEST_DATABASE_URL is not set" in out
    assert "passed" not in out and "hunter2" not in out and "gaierror" not in out


def test_the_run_uses_local_storage_only() -> None:
    assert os.environ["STORAGE_BACKEND"] == "local"
    assert [name for name in os.environ if name.startswith("EDGEMASON_S3_")] == []


def test_s3_settings_from_outside_are_ignored() -> None:
    res = _pytest(
        "tests/test_test_database_rule.py::test_the_run_uses_local_storage_only",
        STORAGE_BACKEND="s3",
        EDGEMASON_S3_ENDPOINT_URL="https://s3.invalid",
        EDGEMASON_S3_BUCKET="real-bucket",
        EDGEMASON_S3_ACCESS_KEY_ID="key",
        EDGEMASON_S3_SECRET_ACCESS_KEY="secret",
    )

    assert res.returncode == 0, res.stdout + res.stderr


def test_the_environment_wins_over_the_file(tmp_path: Path) -> None:
    file = tmp_path / ".env.test"
    file.write_text(f"TEST_DATABASE_URL={BRANCH_URL}\n")

    assert choose_test_database({"TEST_DATABASE_URL": LOCAL_URL}, file) == LOCAL_URL
    assert choose_test_database({}, file) == BRANCH_URL


def test_nothing_is_chosen_from_database_url(tmp_path: Path) -> None:
    with pytest.raises(NoTestDatabase):
        choose_test_database({"DATABASE_URL": LOCAL_URL}, tmp_path / "missing")


@pytest.mark.parametrize(
    "url",
    [
        LOCAL_URL,
        "postgresql+asyncpg://u:p@127.0.0.1:5432/edgemason",
        "postgresql+asyncpg://u:p@[::1]/edgemason",
        BRANCH_URL,
    ],
)
def test_a_local_or_separate_database_is_accepted(url: str) -> None:
    require_test_database(url, [APP_URL])


def test_a_local_database_may_be_the_apps_own() -> None:
    require_test_database(LOCAL_URL, [LOCAL_URL])


@pytest.mark.parametrize(
    "url",
    [
        APP_URL,
        # Another database, user or connection pool on the app's server is still its server.
        "postgresql+asyncpg://other:hunter2@EP-APP.db.invalid/scratch",
        "postgresql+asyncpg://someone:hunter2@ep-app-pooler.db.invalid/prod",
        "postgresql+asyncpg://u:hunter2@localhost/prod?host=ep-app.db.invalid",
        "postgresql+asyncpg://u:hunter2@ep-branch.db.invalid/prod?dsn=postgresql://x/y",
        # No host: the driver would take one from PGHOST.
        "postgresql+asyncpg:///prod",
        "hunter2 is not an address",
    ],
)
def test_the_apps_server_and_unclear_addresses_are_refused(url: str) -> None:
    with pytest.raises(NoTestDatabase) as refusal:
        require_test_database(url, [APP_URL])
    assert "hunter2" not in str(refusal.value)


def test_migrations_run_from_the_tests_follow_the_same_rule() -> None:
    with pytest.raises(NoTestDatabase):
        _alembic("postgresql+asyncpg:///prod", "upgrade", "head")
