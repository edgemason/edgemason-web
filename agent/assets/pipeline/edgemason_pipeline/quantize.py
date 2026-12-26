from collections.abc import Sequence
from pathlib import Path
import shutil

import numpy as np
import onnx
from onnxruntime.quantization import QuantFormat, QuantType, quantize_static

from edgemason_pipeline.dataset import TensorCalibrationDataReader
from edgemason_pipeline.sensitivity import QUANTIZABLE_OPS

MENU = ["fp32", "int8_full", "int8_k1", "int8_k2", "int8_k4"]
EXECUTION_ORDER = ["fp32", "int8_k1", "int8_k2", "int8_k4", "int8_full"]

UNQUANTIZABLE_OPS = {"Loop", "Scan", "If", "NonMaxSuppression"}


def check_unquantizable_op(model_path: Path) -> str | None:
    model = onnx.load(str(model_path), load_external_data=False)
    has_quantizable = False
    for node in model.graph.node:
        if node.op_type in UNQUANTIZABLE_OPS:
            return node.op_type
        if node.op_type in QUANTIZABLE_OPS:
            has_quantizable = True
    if not has_quantizable:
        return "no_quantizable_ops"
    return None


def build_candidate(
    recipe: str,
    input_model_path: Path,
    output_path: Path,
    cal_tensors: Sequence[np.ndarray],
    input_name: str,
    sensitivity_rankings: list[dict],
    calibration_cache: Path | None = None,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if recipe == "fp32":
        shutil.copy2(input_model_path, output_path)
        return

    k_map = {"int8_full": 0, "int8_k1": 1, "int8_k2": 2, "int8_k4": 4}
    if recipe not in k_map:
        raise ValueError(f"Unknown recipe: {recipe}")

    k = k_map[recipe]
    exclude = [r["node"] for r in sensitivity_rankings[:k]]
    if calibration_cache is not None:
        quantize_static(
            model_input=str(input_model_path),
            model_output=str(output_path),
            calibration_data_reader=None,  # type: ignore[arg-type]  # don't measure again
            quant_format=QuantFormat.QDQ,
            activation_type=QuantType.QInt8,
            weight_type=QuantType.QInt8,
            nodes_to_exclude=exclude,
            calibration_cache_path=str(calibration_cache),  # read saved ranges
        )
    else:
        reader = TensorCalibrationDataReader(input_name, cal_tensors)
        quantize_static(
            model_input=str(input_model_path),
            model_output=str(output_path),
            calibration_data_reader=reader,  # measure now (old/fallback path)
            quant_format=QuantFormat.QDQ,
            activation_type=QuantType.QInt8,
            weight_type=QuantType.QInt8,
            nodes_to_exclude=exclude,
        )
