"""§6.5: a second run reuses the saved layer ranking and builds only what's missing."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import textwrap
import time

import pytest

from tests.driver_helpers import PIPELINE_DIR, TOY_DATASET, TOY_MODEL, drive


def built(run) -> list[str]:
    return [m["recipe"] for m in run.of("candidate")]


def test_only_the_named_recipes_are_built_from_the_saved_ranking(tmp_path: Path) -> None:
    first = drive(tmp_path / "first")
    ranking = first.of("breakpoint")[-1]["ranking"]
    # A scan would not give this order, so it shows that no scan ran.
    saved = list(reversed(ranking))
    ranking_file = tmp_path / "ranking.json"
    ranking_file.write_text(json.dumps(saved))

    run = drive(tmp_path / "second", "--only", "int8_k4,int8_k1", "--ranking-file", str(ranking_file))

    assert run.returncode == 0, run.log_file.read_text()
    assert built(run) == ["int8_k1", "int8_k4"]
    assert {p.name for p in run.work_dir.glob("*.onnx")} == {"int8_k1.onnx", "int8_k4.onnx"}
    building = [m for m in run.of("breakpoint") if m["step"] == "building"]
    assert [m["recipe"] for m in building] == ["int8_k1", "int8_k4"]
    assert building[0]["ranking"] == saved
    assert Path(building[0]["inputs_path"]).is_file()
    assert "sensitivity scan" not in run.log_file.read_text().lower()


def test_building_nothing_still_prepares_the_test_images(tmp_path: Path) -> None:
    run = drive(tmp_path, "--only", "")

    assert run.returncode == 0, run.log_file.read_text()
    assert built(run) == []
    [ready] = [m for m in run.of("breakpoint") if m["step"] == "building"]
    assert "recipe" not in ready
    assert Path(ready["inputs_path"]).is_file()


def test_leftovers_of_a_killed_scan_do_not_spoil_the_next(tmp_path: Path) -> None:
    clean = drive(tmp_path / "clean")
    work = tmp_path / "dirty" / "work"
    work.mkdir(parents=True)
    (work / "input.onnx").write_bytes(TOY_MODEL.read_bytes())
    for i in range(8):
        os.symlink(work / "input.onnx", work / f"_sensitivity_in_{i}.onnx")

    run = drive(tmp_path / "dirty")

    assert run.returncode == 0, run.log_file.read_text()
    assert "failed layer" not in run.log_file.read_text()
    assert run.of("breakpoint")[-1]["ranking"] == clean.of("breakpoint")[-1]["ranking"]


@pytest.mark.skipif(os.name != "posix", reason="Windows uses a job object in the agent")
def test_a_killed_agent_takes_the_driver_and_its_workers_along(tmp_path: Path) -> None:
    """The stand-in agent starts the driver as a process group, then is killed mid-step."""
    agent = tmp_path / "agent.py"
    agent.write_text(textwrap.dedent(f"""
        import subprocess, sys, time
        driver = subprocess.Popen(
            [sys.executable, "-m", "edgemason_pipeline.driver", "--model", {str(TOY_MODEL)!r},
             "--dataset", {str(TOY_DATASET)!r}, "--preprocess-mode", "imagenet_meanstd",
             "--work-dir", {str(tmp_path / "work")!r}, "--log-file", {str(tmp_path / "scan.log")!r}],
            cwd={str(PIPELINE_DIR)!r}, stdout=subprocess.PIPE,
            process_group=0)
        driver.stdout.readline()
        print(driver.pid, flush=True)
        time.sleep(600)
    """))
    # The test holds the driver's input open, so only the watch on its parent can
    # end it, as when it is in the middle of a long step.
    proc = subprocess.Popen(
        [sys.executable, str(agent)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    group = int(proc.stdout.readline())
    # Stands for a worker: in the driver's group, and not watching anything.
    worker = subprocess.Popen(["sleep", "600"], process_group=group)
    try:
        proc.kill()
        proc.wait()
        assert worker.wait(timeout=30) == -signal.SIGKILL
        deadline = time.monotonic() + 30
        while _alive(group):
            assert time.monotonic() < deadline, "the driver is still running"
            time.sleep(0.1)
    finally:
        worker.kill()


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # an orphan nobody has reaped yet is not running
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True
