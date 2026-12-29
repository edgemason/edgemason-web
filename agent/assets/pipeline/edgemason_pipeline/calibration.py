from __future__ import annotations

from collections.abc import Sequence
import os
from pathlib import Path
import shutil
import uuid

import numpy as np
import onnx
from onnxruntime.quantization import QuantFormat, QuantType, quantize_static

from edgemason_pipeline.dataset import TensorCalibrationDataReader

_QUANTIZABLE_OPS = {"Conv", "MatMul", "Gemm"}


def prepare_calibration_cache(
    model_path: Path,
    cal_tensors: Sequence[np.ndarray],
    input_name: str,
    cache_path: Path,
) -> Path:
    """Run one calibration pass via quantize_static and write ranges to cache_path."""
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.unlink(missing_ok=True)

    model = onnx.load(str(model_path), load_external_data=False)
    all_names = [
        node.name
        for node in model.graph.node
        if node.op_type in _QUANTIZABLE_OPS and node.name
    ]

    token = uuid.uuid4().hex[:8]
    tmp_in = cache_path.parent / f"_cal_in_{token}.onnx"
    tmp_inferred = cache_path.parent / f"_cal_in_{token}-inferred.onnx"
    tmp_out = cache_path.parent / f"_cal_out_{token}.onnx"

    reader = TensorCalibrationDataReader(input_name, cal_tensors)
    try:
        try:
            os.symlink(model_path.resolve(), tmp_in)
        except OSError:
            shutil.copy2(model_path, tmp_in)

        quantize_static(
            model_input=str(tmp_in),
            model_output=str(tmp_out),
            calibration_data_reader=reader,
            quant_format=QuantFormat.QDQ,
            activation_type=QuantType.QInt8,
            weight_type=QuantType.QInt8,
            nodes_to_exclude=all_names,
            calibration_cache_path=str(cache_path),
        )
        return cache_path
    finally:
        tmp_in.unlink(missing_ok=True)
        tmp_inferred.unlink(missing_ok=True)
        tmp_out.unlink(missing_ok=True)
