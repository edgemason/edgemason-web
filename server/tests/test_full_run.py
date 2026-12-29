"""One whole test: the real server over HTTP, the real agent with a real pipeline,
and a simulated Pi, through to a winner (spec §11, place 4)."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys

from httpx import AsyncClient
import pytest
import pytest_asyncio
import uvicorn

from app.storage import StorageUnavailable
from tests.conftest import AGENT_DIR, both_backends, httpx_client, pair_device
from tests.test_receive_results import Pi
from tests.test_start_test import create_job, scan_token

FIXTURES = AGENT_DIR / "assets" / "pipeline" / "tests" / "fixtures"

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the full run is a Linux test")


@pytest_asyncio.fixture
async def server_url(app_instance) -> AsyncIterator[str]:
    """The test app on a real port; app_instance has its own artifact folder."""
    # The simulated Pi polls far faster than a real one.
    app_instance.state.settings = replace(app_instance.state.settings, rate_limit_enabled=False)
    # "localhost" here and 127.0.0.1 for the fake bucket: two host names, as in production,
    # so a client drops its token when the server sends it to the bucket.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app_instance, port=port, lifespan="off", log_config=None)
    )
    task = asyncio.create_task(server.serve())
    async with asyncio.timeout(30):
        while not server.started:
            assert not task.done(), "the server did not start"
            await asyncio.sleep(0.05)
    try:
        yield f"http://localhost:{port}"
    finally:
        server.should_exit = True
        await task


def _output(*command: str, cwd: Path = AGENT_DIR) -> str:
    return subprocess.run(command, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _new_computer(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """A built agent, and an empty user account for it to run in."""
    agent = tmp_path / "edgemason-agent"
    _output("mise", "exec", "--", "go", "build", "-o", str(agent), "./cmd/edgemason-agent")
    uv = shutil.which("uv")
    assert uv, "uv is needed for setup-scan"
    home, programs = tmp_path / "home", tmp_path / "programs"
    home.mkdir()
    programs.mkdir()
    xdg_mime = programs / "xdg-mime"  # registering a link must not reach the real desktop
    xdg_mime.write_text("#!/bin/sh\n")
    xdg_mime.chmod(0o755)
    env = {
        "HOME": str(home),
        "PATH": os.pathsep.join([str(programs), str(Path(uv).parent), "/usr/bin", "/bin"]),
        # Downloads are reused; everything else is this new user's own.
        "UV_CACHE_DIR": _output(uv, "cache", "dir"),
        "UV_PYTHON_INSTALL_DIR": _output(uv, "python", "dir"),
    }
    return agent, env


async def _run(env: dict[str, str], *command: str | Path) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(
        *command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    try:
        out, _ = await asyncio.wait_for(process.communicate(), timeout=600)
    finally:
        if process.returncode is None:
            process.kill()
    return process.returncode, out.decode()


async def _measure_until(pi: Pi, done: asyncio.Task) -> list[str]:
    """The Pi polls while the computer works, and until no work is left."""
    measured: list[str] = []
    while True:
        finished = done.done()
        measured += await pi.measure_all()
        if finished:
            return measured
        await asyncio.sleep(0.2)


def _fail_the_first_saves(storage, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The first save of the images and of one model fails. Returns the names that failed."""
    real_save = storage.save
    failed: list[str] = []

    async def _save(src_path: Path, key: str) -> None:
        kind = Path(key).suffix
        if kind not in failed:
            failed.append(kind)
            raise StorageUnavailable()
        await real_save(src_path, key)

    monkeypatch.setattr(storage, "save", _save)
    return failed


@both_backends
@pytest.mark.asyncio
async def test_full_run_from_start_testing_to_a_winner(
    app_instance, server_url: str, fixture_report: dict, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The real agent must treat 503 storage_unavailable as temporary and send again.
    failed_saves = _fail_the_first_saves(app_instance.state.storage, monkeypatch)
    sent: list[tuple[str, bool]] = []  # host, and whether a token went with the request

    async def _record(request) -> None:
        sent.append((request.url.host, "authorization" in request.headers))

    async with httpx_client(
        app_instance.state.settings,
        base_url=server_url,
        timeout=60,
        event_hooks={"request": [_record]},
    ) as client:
        device_id, device_token = await pair_device(client, "alice")
        # pair_device switches the signed-in user only for in-process clients.
        pi = Pi(client, device_id, device_token)
        report = await client.post(
            f"/api/v1/devices/{device_id}/reports",
            json=fixture_report,
            headers={"Authorization": f"Bearer {device_token}"},
        )
        assert report.status_code == 202, report.text
        job_id = await create_job(client, device_id)
        token = await scan_token(client, job_id)

        agent, env = await asyncio.to_thread(_new_computer, tmp_path)
        code, out = await _run(env, agent, "setup-scan", "--server", server_url)
        assert code == 0, out

        scan = asyncio.create_task(
            _run(
                env, agent, "scan",
                "--model", FIXTURES / "toy_cifar.onnx",
                "--dataset", FIXTURES / "toy_dataset.zip",
                "--approve-account", "alice@example.com",
                f"edgemason-agent://scan?job={job_id}&token={token}",
            )
        )
        measured = await _measure_until(pi, scan)
        code, out = await scan
        assert code == 0, out

        job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
        assert job["status"] == "succeeded", (job, out)
        assert job["winner_recipe"] in measured
        assert job["scan"] is None
        for candidate in job["candidates"]:
            if candidate["status"] == "completed":
                download = await client.get(candidate["download_url"])
                assert download.status_code == 200 and download.content

    if app_instance.state.settings.storage_backend == "s3":
        to_bucket = [with_token for host, with_token in sent if host == "127.0.0.1"]
        assert to_bucket and not any(to_bucket)
    assert sorted(failed_saves) == [".npy", ".onnx"]
    keys = await app_instance.state.storage.list_keys()
    assert not [k for k in keys if k.endswith("inputs.npy")]
    # Every model that was saved is one a candidate names: the failures left nothing.
    assert len(keys) == len([c for c in job["candidates"] if c["status"] == "completed"])
    jobs_folder = tmp_path / "home" / ".local" / "share" / "edgemason" / "jobs"
    assert list(jobs_folder.iterdir()) == []
