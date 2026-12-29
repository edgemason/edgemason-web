from collections.abc import Sequence
from pathlib import Path

import numpy as np

MAX_INPUTS_SAMPLES = 100  # part of the device inputs pack contract


def save_inputs(path: Path, eval_samples: Sequence[tuple[np.ndarray, int]]) -> Path:
    """Write the images the Pi benchmarks with: preprocessed, without names or labels."""
    tensors = [t for t, _ in eval_samples[:MAX_INPUTS_SAMPLES]]
    np.save(path, np.concatenate(tensors, axis=0).astype(np.float32))
    return path
