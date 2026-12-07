from pathlib import Path

import numpy as np
import onnx
from onnxruntime.quantization import QuantFormat, QuantType, quantize_static

from app.optimizer.dataset import ListCalibrationDataReader
from app.optimizer.evaluate import measure_accuracy

QUANTIZABLE_OPS = {"Conv", "MatMul", "Gemm"}


def get_quantizable_nodes(model_path: Path) -> list[tuple[str, str]]:
    """Returns [(node_name, op_type), ...] for quantizable layers."""
    model = onnx.load(str(model_path), load_external_data=False)
    nodes: list[tuple[str, str]] = []
    for node in model.graph.node:
        if node.op_type in QUANTIZABLE_OPS and node.name:
            nodes.append((node.name, node.op_type))
    return nodes


def run_sensitivity_scan(
    model_path: Path,
    cal_tensors: list[np.ndarray],
    eval_samples: list[tuple[np.ndarray, int]],
    input_name: str,
    baseline_acc: float,
    work_dir: Path,
) -> list[dict]:
    nodes = get_quantizable_nodes(model_path)
    all_names = [name for name, _ in nodes]
    tmp_out = work_dir / "_sensitivity_tmp.onnx"
    results: list[dict] = []

    try:
        for node_name, op_type in nodes:
            exclude = [n for n in all_names if n != node_name]
            reader = ListCalibrationDataReader(input_name, cal_tensors)
            try:
                quantize_static(
                    model_input=str(model_path),
                    model_output=str(tmp_out),
                    calibration_data_reader=reader,
                    quant_format=QuantFormat.QDQ,
                    activation_type=QuantType.QInt8,
                    weight_type=QuantType.QInt8,
                    nodes_to_exclude=exclude,
                )
                acc = measure_accuracy(tmp_out, eval_samples, input_name)
                sens = baseline_acc - acc
            except Exception:
                sens = 0.0
            finally:
                tmp_out.unlink(missing_ok=True)
            results.append({"node": node_name, "op_type": op_type, "sensitivity": sens})
    finally:
        tmp_out.unlink(missing_ok=True)

    results.sort(key=lambda r: (-r["sensitivity"], r["node"]))
    return results
