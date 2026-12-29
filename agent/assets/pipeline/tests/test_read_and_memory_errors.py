"""A read or memory error is not a property of a layer: it fails the run instead of scoring 0.0."""

import os
from pathlib import Path
import shutil

from PIL import Image
import pytest

from edgemason_pipeline.calibration import prepare_calibration_cache
from edgemason_pipeline.dataset import load_and_validate_dataset
from edgemason_pipeline.driver import error_reason
from edgemason_pipeline.sensitivity import run_sensitivity_scan
from tests.driver_helpers import TOY_DATASET, TOY_MODEL, answer, finish, read_message, start
from tests.scan_helpers import (
    cannot_write_conv2,
    out_of_memory_on_conv2,
    runtime_out_of_memory_on_conv2,
)


def damage(dataset: Path) -> None:
    """Make every image unreadable, leaving the size and the time as they were."""
    before = dataset.stat()
    data = bytearray(dataset.read_bytes())
    directory = data.find(b"PK\x01\x02")
    data[:directory] = bytes(directory)
    with dataset.open("r+b") as file:
        file.write(data)
    os.utime(dataset, ns=(before.st_atime_ns, before.st_mtime_ns))


def scan(tmp_path: Path, workers: int, **kwargs) -> list[dict]:
    cache = tmp_path / "ranges.json"
    cache.write_text("{}")
    kwargs.setdefault("eval_samples", [])
    return run_sensitivity_scan(
        TOY_MODEL, [], kwargs.pop("eval_samples"), "input", 1.0, tmp_path,
        workers=workers, calibration_cache=cache, **kwargs,
    )


@pytest.mark.parametrize("workers", [1, 2])
def test_images_that_can_no_longer_be_read_fail_the_scan(workers: int, tmp_path: Path) -> None:
    dataset = tmp_path / "data.zip"
    shutil.copyfile(TOY_DATASET, dataset)
    prepared = load_and_validate_dataset(dataset, TOY_MODEL, "imagenet_meanstd")
    cache = tmp_path / "ranges.json"
    prepare_calibration_cache(TOY_MODEL, prepared.cal_tensors, prepared.input_name, cache)
    damage(dataset)

    with pytest.raises(OSError, match="Could not read the dataset file 'data.zip'"):
        run_sensitivity_scan(
            TOY_MODEL, prepared.cal_tensors, prepared.eval_samples, prepared.input_name,
            1.0, tmp_path, workers=workers, calibration_cache=cache,
        )


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize(
    ("score_fn", "error"),
    [
        (out_of_memory_on_conv2, MemoryError),
        (runtime_out_of_memory_on_conv2, RuntimeError),
        (cannot_write_conv2, OSError),
    ],
)
def test_a_machine_error_while_scoring_fails_the_scan(workers, score_fn, error, tmp_path: Path) -> None:
    with pytest.raises(error):
        scan(tmp_path, workers, score_fn=score_fn)


def test_running_out_of_memory_is_said_plainly() -> None:
    assert error_reason(MemoryError()) == (
        "The computer ran out of memory. Close other programs, then start the test again."
    )
    assert error_reason(ValueError("boom")) == "boom"


def test_running_out_of_memory_is_not_a_corrupt_image(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_memory(*args, **kwargs):
        raise MemoryError

    monkeypatch.setattr(Image, "open", no_memory)
    with pytest.raises(MemoryError):
        load_and_validate_dataset(TOY_DATASET, TOY_MODEL, "imagenet_meanstd")


def test_a_candidate_whose_images_cannot_be_read_fails_the_run(tmp_path: Path) -> None:
    dataset = tmp_path / "data.zip"
    shutil.copyfile(TOY_DATASET, dataset)
    proc, run = start(tmp_path, dataset=dataset)
    try:
        while (message := read_message(proc, run)) is not None:
            if message.get("recipe") == "int8_k1" and message["type"] == "breakpoint":
                damage(dataset)
            if message["type"] in ("breakpoint", "candidate"):
                answer(proc)
        finish(proc, run)
    finally:
        proc.kill()

    assert run.returncode == 1
    assert run.last["type"] == "error"
    assert "Could not read the dataset file 'data.zip'" in run.last["reason"]
    assert [m["recipe"] for m in run.of("candidate")] == ["fp32"]
