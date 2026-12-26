"""The number of scan workers follows the memory free at the time, not only the CPUs."""

import logging
import os
from pathlib import Path

import pytest

from edgemason_pipeline import memory, sensitivity
from edgemason_pipeline.sensitivity import resolve_scan_workers, run_sensitivity_scan
from tests.driver_helpers import TOY_MODEL
from tests.scan_helpers import fake_score

MiB = 1024 * 1024
MODEL_BYTES = 100 * MiB


@pytest.fixture(autouse=True)
def sixteen_cpus(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "process_cpu_count", lambda: 16)
    monkeypatch.delenv("EDGEMASON_SCAN_WORKERS", raising=False)


def free(monkeypatch: pytest.MonkeyPatch, amount: int | None) -> None:
    monkeypatch.setattr(sensitivity, "available_memory", lambda: amount)


def workers(monkeypatch: pytest.MonkeyPatch, free_bytes: int | None, image_bytes: int = 0) -> int:
    free(monkeypatch, free_bytes)
    return resolve_scan_workers(None, 50, MODEL_BYTES, image_bytes)


def test_fewer_workers_when_memory_is_low(monkeypatch: pytest.MonkeyPatch) -> None:
    assert workers(monkeypatch, 64 * 1024 * MiB) == 15
    # A worker for a 100 MB model is reckoned at 600 MB, and 512 MB is left alone.
    assert workers(monkeypatch, 512 * MiB + 3 * 600 * MiB) == 3
    assert workers(monkeypatch, 512 * MiB + 3 * 600 * MiB - 1) == 2


def test_fewer_workers_for_larger_images(monkeypatch: pytest.MonkeyPatch) -> None:
    room = 512 * MiB + 3 * 1368 * MiB
    assert workers(monkeypatch, room) == 6
    # 1024x1024x3 floats are 12 MB, reckoned at another 768 MB for each worker.
    assert workers(monkeypatch, room, image_bytes=12 * MiB) == 3


def test_at_least_one_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    assert workers(monkeypatch, 0) == 1


def test_cpu_count_alone_when_free_memory_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    assert workers(monkeypatch, None) == 15


def test_the_setting_still_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EDGEMASON_SCAN_WORKERS", "4")
    assert workers(monkeypatch, 0) == 4


def test_a_scan_uses_the_free_memory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    free(monkeypatch, 0)
    cache = tmp_path / "ranges.json"
    cache.write_text("{}")
    with caplog.at_level(logging.INFO):
        run_sensitivity_scan(
            TOY_MODEL, [], [], "input", 1.0, tmp_path, score_fn=fake_score, calibration_cache=cache
        )
    assert "workers=1 " in caplog.text


def test_free_memory_is_read_on_this_computer() -> None:
    amount = memory.available_memory()
    assert amount is not None and amount > 16 * MiB


def test_free_memory_on_macos() -> None:
    report = (
        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
        "Pages free:                                1000.\n"
        "Pages active:                              5000.\n"
        "Pages inactive:                             200.\n"
        "Pages speculative:                           30.\n"
    )
    assert memory.parse_vm_stat(report) == 1230 * 16384
