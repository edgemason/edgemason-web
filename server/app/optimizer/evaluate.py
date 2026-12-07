from pathlib import Path

import numpy as np
import onnxruntime as ort


def measure_accuracy(
    onnx_path: Path,
    eval_samples: list[tuple[np.ndarray, int]],
    input_name: str,
) -> float:
    if not eval_samples:
        return 0.0
    sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    correct = 0
    for tensor, label in eval_samples:
        out = sess.run(None, {input_name: tensor})[0]
        flat = np.asarray(out).reshape(-1)
        if flat.size == 1:
            pred = int(flat[0] >= 0.5)
        else:
            pred = int(np.argmax(flat))
        if pred == label:
            correct += 1
    return correct / len(eval_samples)
