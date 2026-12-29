from collections.abc import AsyncIterator
import io
import json
import logging
import os
from pathlib import Path
import subprocess
import tempfile
import uuid

import boto3
from httpx import ASGITransport, AsyncClient, AsyncHTTPTransport
from moto.server import ThreadedMotoServer
import pytest
import pytest_asyncio
from sqlalchemy import text

from tests.database_guard import (
    APP_URL_KEPT,
    ENV_TEST_FILE,
    NoTestDatabase,
    app_database_urls,
    choose_test_database,
    require_test_database,
)

# Everything here runs before the app is imported, which reads server/.env: that file
# may name the real bucket and the real database.
os.environ["STORAGE_BACKEND"] = "local"
try:
    _test_url = choose_test_database(os.environ, ENV_TEST_FILE)
    require_test_database(_test_url, app_database_urls())
    _refusal = None
except NoTestDatabase as refusal:
    # An address that leads nowhere, until pytest_configure stops the run.
    _test_url, _refusal = "postgresql+asyncpg://nobody@127.0.0.1:1/none", str(refusal)
os.environ.setdefault(APP_URL_KEPT, os.environ.get("DATABASE_URL", ""))
os.environ["DATABASE_URL"] = _test_url
if _refusal is None:
    os.environ["TEST_DATABASE_URL"] = _test_url

from app.auth import current_user
from app.auth.upsert import upsert_user
from app.config import Settings, get_settings
from app.db import create_engine_and_sessionmaker
from app.main import create_app
from app.ratelimit import InMemorySlidingWindow

REPO_ROOT = Path(__file__).resolve().parents[2]
AGENT_DIR = REPO_ROOT / "agent"
# For tests of job files: once on this machine's disk, once in a bucket (moto's server).
both_backends = pytest.mark.parametrize("storage_backend", ["local", "s3"], indirect=True)
# Made up: they open nothing but the fake bucket.
FAKE_S3 = {
    "s3_region": "us-east-1",
    "s3_access_key_id": "made-up-key-id",
    "s3_secret_access_key": "made-up-secret",
}


def pytest_configure() -> None:
    """Runs before any test or fixture, so nothing has reached the database yet."""
    if _refusal:
        pytest.exit(_refusal, returncode=pytest.ExitCode.USAGE_ERROR)
    # Never cloud storage, whatever the environment or server/.env says.
    os.environ["STORAGE_BACKEND"] = "local"
    for name in [n for n in os.environ if n.startswith(("EDGEMASON_S3_", "AWS_"))]:
        del os.environ[name]
    os.environ["AWS_CONFIG_FILE"] = os.environ["AWS_SHARED_CREDENTIALS_FILE"] = os.devnull


def synthesize_fixture_report(fixture_name: str = "pi5-64-healthy") -> dict:
    """Synthesize a capability report using the Go agent's fake-source helper."""
    if fixture_name != "pi5-64-healthy":
        raise ValueError(f"Unsupported fixture {fixture_name}")
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        env = os.environ.copy()
        env["EDGEMASON_REPORT_OUT"] = str(tmp_path)
        res = subprocess.run(
            ["mise", "exec", "--", "go", "test", "./cmd/edgemason-agent", "-run", "TestWriteFixtureReport"],
            cwd=AGENT_DIR,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Go fixture helper failed:\n{res.stdout}\n{res.stderr}")
        return json.loads(tmp_path.read_text(encoding="utf-8"))
    finally:
        tmp_path.unlink(missing_ok=True)


@pytest.fixture(scope="session")
def fixture_report() -> dict:
    return synthesize_fixture_report("pi5-64-healthy")


def set_auth_user(app, handle: str | None) -> None:
    """Override current_user in tests; pass None to restore real Clerk auth."""
    if handle is None:
        app.dependency_overrides.pop(current_user, None)
        return

    async def _override():
        async with app.state.session_maker() as db:
            return await upsert_user(
                db,
                clerk_user_id=f"user_{handle}",
                email=f"{handle}@example.com",
                email_verified=True,
            )

    app.dependency_overrides[current_user] = _override


@pytest.fixture(scope="session")
def fake_s3():
    """The address of a fake S3 service on this machine."""
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    try:
        yield f"http://127.0.0.1:{server.get_host_and_port()[1]}"
    finally:
        server.stop()


@pytest.fixture
def storage_backend(request) -> str:
    return getattr(request, "param", "local")


def _bucket_settings(endpoint: str) -> dict:
    """A new empty bucket, and the settings that point the app at it."""
    bucket = f"test-{uuid.uuid4().hex}"
    boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=FAKE_S3["s3_region"],
        aws_access_key_id=FAKE_S3["s3_access_key_id"],
        aws_secret_access_key=FAKE_S3["s3_secret_access_key"],
    ).create_bucket(Bucket=bucket)
    return {"storage_backend": "s3", "s3_endpoint_url": endpoint, "s3_bucket": bucket, **FAKE_S3}


@pytest_asyncio.fixture
async def app_instance(tmp_path: Path, storage_backend: str, request):
    bucket_settings = (
        _bucket_settings(request.getfixturevalue("fake_s3")) if storage_backend == "s3" else {}
    )
    base_settings = get_settings()
    settings = Settings(
        database_url=base_settings.database_url,
        web_base_url="http://testserver",
        schema_path=base_settings.schema_path,
        artifact_dir=tmp_path / "artifacts",
        clerk_secret_key=base_settings.clerk_secret_key or "test_secret_placeholder",
        clerk_publishable_key=base_settings.clerk_publishable_key or "test_publishable_placeholder",
        clerk_frontend_api=base_settings.clerk_frontend_api or "https://example.clerk.accounts.dev",
        **bucket_settings,
    )
    app = create_app(settings, start_cleanup=False)
    engine, session_maker = create_engine_and_sessionmaker(settings.database_url)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_maker = session_maker
    from app.schema import load_report_validator

    app.state.report_validator = load_report_validator(settings.schema_path)
    set_auth_user(app, "alice")

    async with engine.begin() as conn:
        await conn.execute(
            text(
                "TRUNCATE TABLE job_candidates, jobs, artifacts, reports, devices, device_codes, users RESTART IDENTITY CASCADE"
            )
        )

    try:
        yield app
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


@pytest_asyncio.fixture
async def client(app_instance) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app_instance)
    settings = app_instance.state.settings
    async with httpx_client(settings, transport=transport, base_url="http://testserver") as ac:
        yield ac


def httpx_client(settings: Settings, **kwargs) -> AsyncClient:
    """A client that downloads as the browser and the Pi do, following the server to the bucket."""
    if settings.storage_backend == "s3":
        # The app's own transport cannot reach the bucket, so that address gets a real one.
        kwargs.update(
            mounts={settings.s3_endpoint_url: AsyncHTTPTransport()}, follow_redirects=True
        )
    return AsyncClient(**kwargs)


class FakeClock:
    def __init__(self, start: float = 1_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def fake_clock(app_instance) -> FakeClock:
    clock = FakeClock()
    app_instance.state.rate_limiter = InMemorySlidingWindow(
        max_keys=app_instance.state.settings.rl_max_keys,
        clock=clock,
    )
    return clock


@pytest_asyncio.fixture
async def client_from(app_instance):
    clients: list[AsyncClient] = []

    def _make(ip: str) -> AsyncClient:
        transport = ASGITransport(app=app_instance, client=(ip, 1234))
        ac = AsyncClient(transport=transport, base_url="http://testserver")
        clients.append(ac)
        return ac

    try:
        yield _make
    finally:
        for ac in clients:
            await ac.aclose()


class LogCapture:
    def __init__(self, stream: io.StringIO) -> None:
        self.stream = stream

    @property
    def raw_lines(self) -> list[str]:
        return [line for line in self.stream.getvalue().splitlines() if line.strip()]

    @property
    def records(self) -> list[dict]:
        return [json.loads(line) for line in self.raw_lines]

    def events(self, name: str) -> list[dict]:
        return [r for r in self.records if r.get("event") == name]

    def clear(self) -> None:
        self.stream.seek(0)
        self.stream.truncate(0)


@pytest.fixture
def capture_json_logs() -> LogCapture:
    from app.logs import JsonFormatter

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    prev_level = root.level
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)
    orig_call_handlers = logging.Logger.callHandlers

    def _wrapped_call_handlers(self: logging.Logger, record: logging.LogRecord) -> None:
        orig_call_handlers(self, record)
        c: logging.Logger | None = self
        while c is not None:
            if c is root:
                if root.level == logging.NOTSET or record.levelno >= root.level:
                    handler.emit(record)
                break
            if not c.propagate:
                break
            c = c.parent

    logging.Logger.callHandlers = _wrapped_call_handlers  # type: ignore[method-assign]
    try:
        yield LogCapture(stream)
    finally:
        logging.Logger.callHandlers = orig_call_handlers  # type: ignore[method-assign]
        root.setLevel(prev_level)


async def pair_device(client: AsyncClient, user_handle: str) -> tuple[int, str]:
    app = getattr(getattr(client, "_transport", None), "app", None)
    if app is not None:
        set_auth_user(app, user_handle)

    code_resp = await client.post("/api/v1/device/code")
    assert code_resp.status_code == 200
    code_data = code_resp.json()

    pair_resp = await client.post(
        "/api/v1/pair",
        json={"user_code": code_data["user_code"]},
    )
    assert pair_resp.status_code == 200
    assert pair_resp.json() == {"paired": True}

    tok_resp = await client.post(
        "/api/v1/device/token",
        json={"device_code": code_data["device_code"]},
    )
    assert tok_resp.status_code == 200
    tok_data = tok_resp.json()
    return tok_data["device_id"], tok_data["device_token"]
