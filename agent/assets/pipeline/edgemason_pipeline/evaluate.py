from collections.abc import Sequence
from pathlib import Path

import numpy as np
import onnxruntime as ort

TOP_K = 5  # top-5 accuracy metric contract


def measure_top1_top5(
    onnx_path: Path,
    eval_samples: Sequence[tuple[np.ndarray, int]],
    input_name: str,
    intra_op_threads: int = 0,
) -> tuple[float, float | None]:
    """Top-5 is None when the model has too few classes for it to mean anything."""
    if not eval_samples:
        return 0.0, None
    sess_options = ort.SessionOptions()
    sess_options.intra_op_num_threads = intra_op_threads
    sess = ort.InferenceSession(
        str(onnx_path),
        sess_options=sess_options,
        providers=["CPUExecutionProvider"],
    )
    correct_top1 = 0
    correct_top5 = 0
    num_classes = 0
    for tensor, label in eval_samples:
        out = sess.run(None, {input_name: tensor})[0]
        flat = np.asarray(out).reshape(-1)
        num_classes = flat.size
        if flat.size == 1:
            pred = int(flat[0] >= 0.5)
        else:
            pred = int(np.argmax(flat))
            if flat.size > TOP_K and label in np.argpartition(flat, -TOP_K)[-TOP_K:]:
                correct_top5 += 1
        if pred == label:
            correct_top1 += 1
    top1 = correct_top1 / len(eval_samples)
    top5 = correct_top5 / len(eval_samples) if num_classes > TOP_K else None
    return top1, top5


def measure_accuracy(
    onnx_path: Path,
    eval_samples: Sequence[tuple[np.ndarray, int]],
    input_name: str,
    intra_op_threads: int = 0,
) -> float:
    return measure_top1_top5(
        onnx_path,
        eval_samples,
        input_name,
        intra_op_threads=intra_op_threads,
    )[0]
