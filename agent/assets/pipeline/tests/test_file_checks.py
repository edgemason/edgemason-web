"""L3: each check the upload routes did (spec F10) fails with the same message."""

from pathlib import Path
import zipfile

import pytest

from tests.driver_helpers import drive


def make_zip(path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return path


def calibration(count: int, cls: str = "cats") -> dict[str, bytes]:
    return {f"calibration/{cls}/{i}.png": f"cal_{i}".encode() for i in range(count)}


def error_of(tmp_path: Path, *extra: str, **files) -> str:
    run = drive(tmp_path, *extra, **files)
    assert run.returncode == 1
    assert run.last["type"] == "error"
    assert not run.of("candidate")
    assert not (run.work_dir / "input.onnx").exists()
    return run.last["reason"]


def test_model_that_is_not_onnx(tmp_path: Path) -> None:
    model = tmp_path / "broken.onnx"
    model.write_bytes(b"not a model")

    reason = error_of(tmp_path, model=model)

    assert reason.startswith(
        "The uploaded model file ('broken.onnx') is not a valid ONNX model and could not be loaded: "
    )


def test_dataset_that_is_not_a_zip(tmp_path: Path) -> None:
    dataset = tmp_path / "bad.zip"
    dataset.write_bytes(b"not-a-zip")

    reason = error_of(tmp_path, dataset=dataset)

    assert reason.startswith("The uploaded dataset file is not a valid ZIP archive: ")


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        pytest.param(
            calibration(1),
            "Dataset ZIP is missing a required split folder: expected calibration/ and eval/ "
            "with class subfolders at the top level, found [calibration].",
            id="no eval folder",
        ),
        pytest.param(
            {**calibration(100), "eval/cats/e0.png": b"ec0", "eval/dogs/e1.png": b"ed1"},
            "Dataset class folders do not match between calibration/ and eval/: "
            "1 missing from calibration/ (dogs); 0 missing from eval/.",
            id="different classes",
        ),
        pytest.param(
            {**calibration(25), "eval/cats/e0.png": b"ec0"},
            "Calibration split has too few images in calibration/: expected >= 100 images, got 25.",
            id="too few calibration images",
        ),
        pytest.param(
            {**calibration(100), "eval/cats/dup.png": b"cal_0"},
            "Image appears in both calibration/ and eval/: eval/cats/dup.png",
            id="image in both splits",
        ),
    ],
)
def test_dataset_rules(tmp_path: Path, entries: dict[str, bytes], message: str) -> None:
    assert error_of(tmp_path, dataset=make_zip(tmp_path / "ds.zip", entries)) == message


def class_folders(split: str, names: range) -> dict[str, bytes]:
    return {f"{split}/{name}/a.png": f"{split}_{name}".encode() for name in names}


def test_many_missing_classes_are_counted_with_a_few_examples_in_numeric_order(tmp_path: Path) -> None:
    entries = {**class_folders("calibration", range(1000)), **class_folders("eval", range(993, 2000))}

    reason = error_of(tmp_path, dataset=make_zip(tmp_path / "ds.zip", entries))

    assert reason == (
        "Dataset class folders do not match between calibration/ and eval/: "
        "1000 missing from calibration/ (1000, 1001, 1002, 1003, 1004, ...); "
        "993 missing from eval/ (0, 1, 2, 3, 4, ...)."
    )


def test_many_top_folders_are_not_all_listed(tmp_path: Path) -> None:
    entries = {f"{name}/a.png": b"x" for name in range(1000)}

    reason = error_of(tmp_path, dataset=make_zip(tmp_path / "ds.zip", entries))

    assert reason == (
        "Dataset ZIP is missing a required split folder: expected calibration/ and eval/ "
        "with class subfolders at the top level, found [0, 1, 2, 3, 4, ...]."
    )


def test_check_only_reports_a_problem_without_starting(tmp_path: Path) -> None:
    dataset = make_zip(tmp_path / "ds.zip", calibration(1))

    run = drive(tmp_path, "--check-only", dataset=dataset)

    assert run.returncode == 1
    assert [m["type"] for m in run.messages] == ["error"]


def test_check_only_accepts_good_files_without_starting(tmp_path: Path) -> None:
    run = drive(tmp_path, "--check-only")

    assert run.returncode == 0
    assert run.messages == [{"type": "done", "eval_warnings": []}]
    assert not run.work_dir.exists()
