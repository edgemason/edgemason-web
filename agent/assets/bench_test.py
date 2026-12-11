import json
from pathlib import Path
import subprocess
import sys

import numpy as np

BENCH_PY = Path(__file__).resolve().parent / "bench.py"
TOY_MODEL = Path(__file__).resolve().parents[2] / "server" / "tests" / "fixtures" / "toy_cifar.onnx"


def test_bench_py_deterministic_output(tmp_path: Path) -> None:
    inputs_path = tmp_path / "inputs.npy"
    rng = np.random.default_rng(0)
    arr = rng.random((16, 3, 32, 32), dtype=np.float32)
    np.save(inputs_path, arr)

    results = []
    for _ in range(2):
        proc = subprocess.run(
            [
                sys.executable,
                str(BENCH_PY),
                "--model",
                str(TOY_MODEL),
                "--inputs",
                str(inputs_path),
                "--warmup",
                "5",
                "--iters",
                "50",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout.strip())
        assert data["warmup_runs"] == 5
        assert data["benchmark_runs"] == 50
        assert data["bench_version"] == "0.3.0"
        assert data["p50_ms"] > 0
        assert data["p95_ms"] >= data["p50_ms"]
        assert data["peak_memory_mb"] > 0
        results.append(data)

    assert abs(results[0]["p50_ms"] - results[1]["p50_ms"]) <= 1.0
