"""L2: "stop", or a closed input, ends the driver cleanly at every breakpoint."""

from pathlib import Path

import pytest

from tests.driver_helpers import answer, finish, read_message, start, unexpected_stderr

# Every place the driver waits, in order: the three steps, then before and after
# each of the five candidates.
BREAKPOINTS = 3 + 2 * 5


def run_to(tmp_path: Path, nth: int):
    """Continue until the driver is waiting at its nth breakpoint (0-based)."""
    proc, run = start(tmp_path)
    for i in range(nth + 1):
        assert read_message(proc, run)["type"] in ("breakpoint", "candidate")
        if i < nth:
            answer(proc)
    return proc, run


def assert_clean_end(run) -> None:
    assert run.returncode == 0, run.log_file.read_text()
    assert "Traceback" not in run.log_file.read_text()
    if run.work_dir.exists():
        left = {p.name for p in run.work_dir.iterdir()}
        assert not left & {"input.onnx", "calibration_ranges.json"}
        assert not [name for name in left if name.startswith("_")]


@pytest.mark.parametrize("nth", range(BREAKPOINTS))
def test_stop_at_each_breakpoint(nth: int, tmp_path: Path) -> None:
    proc, run = run_to(tmp_path, nth)
    answer(proc, "stop")
    assert read_message(proc, run) == {"type": "stopped"}
    assert read_message(proc, run) is None
    assert_clean_end(finish(proc, run))


@pytest.mark.parametrize("nth", [0, 2, 3, BREAKPOINTS - 1])
def test_closed_input_at_a_breakpoint(nth: int, tmp_path: Path) -> None:
    proc, run = run_to(tmp_path, nth)
    proc.stdin.close()
    assert read_message(proc, run) == {"type": "stopped"}
    assert read_message(proc, run) is None
    run.returncode = proc.wait(timeout=60)
    assert_clean_end(run)


def test_agent_that_disappears_during_the_scan(tmp_path: Path) -> None:
    """Both pipes go, as when the agent is killed while the driver is working."""
    proc, run = run_to(tmp_path, 2)  # waiting to start the scan
    answer(proc)
    proc.stdin.close()
    proc.stdout.close()
    run.returncode = proc.wait(timeout=120)

    assert_clean_end(run)
    assert unexpected_stderr(proc.stderr.read()) == ""
    assert not (run.work_dir / "fp32.onnx").exists()
