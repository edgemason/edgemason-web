"""L1: the moved pipeline gives what the server gave (recorded before the move)."""

import hashlib
import json
from pathlib import Path

import numpy as np
import onnx
import pytest

from tests.driver_helpers import FIXTURES_DIR, drive

RECORDED = json.loads((FIXTURES_DIR / "server_results.json").read_text())["modes"]


def quantized_layers(path: str) -> list[str]:
    graph = onnx.load(path).graph
    dq = {n.output[0] for n in graph.node if n.op_type == "DequantizeLinear"}
    return sorted(
        n.name for n in graph.node
        if n.op_type in {"Conv", "MatMul", "Gemm"} and len(n.input) > 1 and n.input[1] in dq
    )


@pytest.mark.parametrize("mode", sorted(RECORDED))
def test_matches_recorded_server_results(mode: str, tmp_path: Path) -> None:
    expected = RECORDED[mode]
    run = drive(tmp_path, mode=mode)

    assert run.returncode == 0, run.log_file.read_text()
    assert run.last == {"type": "done", "eval_warnings": []}

    scanning = next(m for m in run.of("breakpoint") if m["step"] == "scanning")
    assert scanning["baseline_accuracy"] == expected["baseline_accuracy"]
    assert scanning["baseline_accuracy_top5"] == expected["baseline_accuracy_top5"]

    building = [m for m in run.of("breakpoint") if m["step"] == "building"]
    assert building[0]["ranking"] == expected["ranking"]
    inputs = np.load(building[0]["inputs_path"])
    assert list(inputs.shape) == expected["inputs"]["shape"]
    assert str(inputs.dtype) == expected["inputs"]["dtype"]
    assert hashlib.sha256(inputs.tobytes()).hexdigest() == expected["inputs"]["sha256"]

    results = {m["recipe"]: m for m in run.of("candidate")}
    assert set(results) == set(expected["candidates"])
    for recipe, want in expected["candidates"].items():
        got = results[recipe]
        assert got["status"] == want["status"], got
        for key in ("accuracy", "accuracy_top5", "accuracy_drop"):
            assert got[key] == want[key], (recipe, key)
        assert quantized_layers(got["path"]) == want["quantized_layers"], recipe


def test_steps_come_in_order(tmp_path: Path) -> None:
    run = drive(tmp_path)

    steps = [(m["type"], m.get("step"), m.get("recipe")) for m in run.messages]
    order = ["fp32", "int8_k1", "int8_k2", "int8_k4", "int8_full"]
    assert steps == [
        ("breakpoint", "validating", None),
        ("breakpoint", "baseline", None),
        ("breakpoint", "scanning", None),
        *[s for r in order for s in (("breakpoint", "building", r), ("candidate", None, r))],
        ("done", None, None),
    ]


def test_logs_go_to_the_log_file_and_nothing_else_is_left_behind(tmp_path: Path) -> None:
    run = drive(tmp_path)

    assert "sensitivity scan" in run.log_file.read_text().lower()
    assert sorted(p.name for p in run.work_dir.iterdir()) == [
        "fp32.onnx", "inputs.npy",
        "int8_full.onnx", "int8_k1.onnx", "int8_k2.onnx", "int8_k4.onnx",
    ]


def test_nothing_is_written_next_to_the_users_files(tmp_path: Path) -> None:
    own = tmp_path / "my files"
    own.mkdir()
    model, dataset = own / "my model.onnx", own / "data.zip"
    model.write_bytes((FIXTURES_DIR / "toy_cifar.onnx").read_bytes())
    dataset.write_bytes((FIXTURES_DIR / "toy_dataset.zip").read_bytes())
    own.chmod(0o500)
    try:
        run = drive(tmp_path, model=model, dataset=dataset)
    finally:
        own.chmod(0o700)

    assert run.returncode == 0, run.log_file.read_text()
    assert [m["status"] for m in run.of("candidate")] == ["built"] * 5
    assert sorted(p.name for p in own.iterdir()) == ["data.zip", "my model.onnx"]
