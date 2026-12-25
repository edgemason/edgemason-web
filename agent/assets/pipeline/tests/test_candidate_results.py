"""Skipped and failed candidates, and bad images, end the way they did on the server."""

from pathlib import Path
import zipfile

from onnx import TensorProto, helper, save

from tests.driver_helpers import TOY_DATASET, answer, drive, finish, read_message, start


def statuses(run) -> list[tuple]:
    return [(m["recipe"], m["status"], m.get("reason")) for m in run.of("candidate")]


def test_models_too_big_for_the_pi_are_skipped(tmp_path: Path) -> None:
    run = drive(tmp_path, "--ram-available-mb", "0.000001")

    assert run.returncode == 0
    assert statuses(run) == [
        (r, "skipped", "exceeds_device_ram")
        for r in ("fp32", "int8_k1", "int8_k2", "int8_k4", "int8_full")
    ]
    assert not list(run.work_dir.glob("*.onnx"))


def test_model_without_quantizable_layers_keeps_only_the_original(tmp_path: Path) -> None:
    graph = helper.make_graph(
        [helper.make_node("Identity", ["x"], ["y"])],
        "identity",
        [helper.make_tensor_value_info("x", TensorProto.FLOAT, [1, 3, 32, 32])],
        [helper.make_tensor_value_info("y", TensorProto.FLOAT, [1, 3, 32, 32])],
    )
    model = tmp_path / "identity.onnx"
    save(helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)], ir_version=8), model)

    run = drive(tmp_path, model=model)

    assert run.returncode == 0, run.log_file.read_text()
    assert [s for _, s, _ in statuses(run)] == ["built"] + ["skipped"] * 4
    assert statuses(run)[1][2] == "op_not_quantizable: no_quantizable_ops"


def test_a_candidate_that_cannot_be_built_does_not_stop_the_others(tmp_path: Path) -> None:
    proc, run = start(tmp_path)
    while (message := read_message(proc, run)) is not None:
        if message.get("recipe") == "int8_k1" and message["type"] == "breakpoint":
            (run.work_dir / "int8_k1.onnx").mkdir()  # makes writing that model fail
        if message["type"] in ("breakpoint", "candidate"):
            answer(proc)
    finish(proc, run)

    assert run.returncode == 0, run.log_file.read_text()
    assert [s for _, s, _ in statuses(run)] == ["built", "failed", "built", "built", "built"]
    assert statuses(run)[1][2]


def with_entry_replaced(tmp_path: Path, name: str, content: bytes) -> Path:
    out = tmp_path / "mutated.zip"
    with zipfile.ZipFile(TOY_DATASET) as zin, zipfile.ZipFile(out, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info, content if info.filename == name else zin.read(info))
    return out


def test_corrupt_calibration_image_ends_the_scan(tmp_path: Path) -> None:
    dataset = with_entry_replaced(tmp_path, "calibration/cats/cal_cat_000.png", b"not-a-png")

    run = drive(tmp_path, dataset=dataset)

    assert run.returncode == 1
    assert run.last["type"] == "error"
    assert run.last["reason"].startswith(
        "Corrupt calibration image 'calibration/cats/cal_cat_000.png': "
    )


def test_corrupt_eval_image_is_skipped_with_a_warning(tmp_path: Path) -> None:
    dataset = with_entry_replaced(tmp_path, "eval/dogs/eval_dog_000.png", b"not-a-png")

    run = drive(tmp_path, dataset=dataset)

    assert run.returncode == 0
    [warning] = run.last["eval_warnings"]
    assert warning.startswith("Skipped corrupt eval image 'eval/dogs/eval_dog_000.png': ")
