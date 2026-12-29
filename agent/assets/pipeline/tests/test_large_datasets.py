"""A dataset of any size: images are read when needed, never all held in memory."""

import io
import os
from pathlib import Path
import pickle
import shutil
import tracemalloc
import zipfile

import numpy as np
from onnx import TensorProto, helper, numpy_helper, save
from PIL import Image
import pytest

from edgemason_pipeline.calibration import prepare_calibration_cache
from edgemason_pipeline.dataset import load_and_validate_dataset
from edgemason_pipeline.evaluate import measure_top1_top5
from edgemason_pipeline.inputs import save_inputs
from edgemason_pipeline.sensitivity import run_sensitivity_scan
from tests.driver_helpers import TOY_DATASET, answer, finish, read_message, start

SIDE = 224
TENSOR_BYTES = 3 * SIDE * SIDE * 4


@pytest.fixture(scope="module")
def big_input_model(tmp_path_factory) -> Path:
    """One quantizable layer on a 224x224 input, so a decoded image is about 0.6 MB."""
    weights = numpy_helper.from_array(np.eye(3, 10, dtype=np.float32), "w")
    graph = helper.make_graph(
        [
            helper.make_node("GlobalAveragePool", ["x"], ["pooled"]),
            helper.make_node("Flatten", ["pooled"], ["flat"]),
            helper.make_node("MatMul", ["flat", "w"], ["y"], name="fc"),
        ],
        "big_input",
        [helper.make_tensor_value_info("x", TensorProto.FLOAT, [1, 3, SIDE, SIDE])],
        [helper.make_tensor_value_info("y", TensorProto.FLOAT, [1, 10])],
        [weights],
    )
    path = tmp_path_factory.mktemp("model") / "big_input.onnx"
    save(helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)], ir_version=8), path)
    return path


def make_dataset(path: Path, images_per_split: int) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for split in ("calibration", "eval"):
            for i in range(images_per_split):
                buf = io.BytesIO()
                Image.new("RGB", (8, 8), (i % 256, i // 256, len(split))).save(buf, format="PNG")
                zf.writestr(f"{split}/cats/{i:05}.png", buf.getvalue())
    return path


def prepare(model: Path, dataset: Path, work: Path) -> None:
    """Everything the driver does with the images, in this process."""
    prepared = load_and_validate_dataset(dataset, model, "zero_to_one")
    baseline, _ = measure_top1_top5(model, prepared.eval_samples, prepared.input_name)
    save_inputs(work / "inputs.npy", prepared.eval_samples)
    cache = work / "ranges.json"
    prepare_calibration_cache(model, prepared.cal_tensors, prepared.input_name, cache)
    run_sensitivity_scan(
        model, prepared.cal_tensors, prepared.eval_samples, prepared.input_name,
        baseline, work, workers=1, calibration_cache=cache,
    )


def peak_bytes(model: Path, tmp_path: Path, images_per_split: int) -> int:
    work = tmp_path / str(images_per_split)
    work.mkdir()
    dataset = make_dataset(work / "ds.zip", images_per_split)
    tracemalloc.start()
    try:
        prepare(model, dataset, work)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_peak_memory_does_not_grow_with_the_number_of_images(big_input_model, tmp_path: Path) -> None:
    peak_bytes(big_input_model, tmp_path, 1)  # imports and caches are not the dataset's
    few = peak_bytes(big_input_model, tmp_path, 120)
    many = peak_bytes(big_input_model, tmp_path, 360)

    # Holding every image would add 360 x 2 x 0.6 MB, about 430 MB.
    assert many - few < 20 * TENSOR_BYTES


def test_workers_are_given_where_the_images_are(big_input_model, tmp_path: Path) -> None:
    dataset = make_dataset(tmp_path / "ds.zip", 40)
    prepared = load_and_validate_dataset(dataset, big_input_model, "zero_to_one")

    sent = pickle.dumps((prepared.cal_tensors, prepared.eval_samples))

    assert len(sent) < TENSOR_BYTES
    cal, samples = pickle.loads(sent)
    assert len(cal) == len(samples) == 40
    np.testing.assert_array_equal(next(iter(cal)), prepared.cal_tensors[0])
    np.testing.assert_array_equal(samples[-1][0], prepared.eval_samples[39][0])


@pytest.mark.parametrize("step", ["scanning", "building"])
def test_a_dataset_that_changes_during_a_run_ends_it_with_a_message(step: str, tmp_path: Path) -> None:
    """The images are read from the user's file for the whole run, so it has to stay as it was."""
    dataset = tmp_path / "data.zip"
    shutil.copyfile(TOY_DATASET, dataset)
    proc, run = start(tmp_path, dataset=dataset)
    try:
        while (message := read_message(proc, run)) is not None:
            if message.get("step") == step:
                os.utime(dataset, ns=(0, 0))
            if message["type"] in ("breakpoint", "candidate"):
                answer(proc)
        finish(proc, run)
    finally:
        proc.kill()

    assert run.returncode == 1
    assert run.last == {
        "type": "error",
        "reason": "The dataset file 'data.zip' changed while it was being used. Start the test again.",
    }
    # The fp32 candidate is a copy with the baseline's accuracy: nothing is read for it.
    assert [m["recipe"] for m in run.of("candidate")] == ([] if step == "scanning" else ["fp32"])
