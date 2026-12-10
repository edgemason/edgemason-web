import argparse
import json
import resource
import sys
import time
import tracemalloc

import numpy as np
import onnxruntime as ort

BENCH_VERSION = "0.3.0"


def main() -> int:
    parser = argparse.ArgumentParser(description="EdgeMason ONNX benchmark runner")
    parser.add_argument("--model", required=True, help="Path to ONNX model")
    parser.add_argument("--inputs", required=True, help="Path to inputs.npy")
    parser.add_argument("--warmup", type=int, default=10, help="Warmup iterations")
    parser.add_argument("--iters", type=int, default=100, help="Timed iterations")
    args = parser.parse_args()

    try:
        inputs = np.load(args.inputs)
        if inputs.ndim < 2 or len(inputs) == 0:
            raise ValueError(f"Expected non-empty batched inputs, got shape {inputs.shape}")

        sess = ort.InferenceSession(args.model, providers=["CPUExecutionProvider"])
        input_name = sess.get_inputs()[0].name
        n_samples = len(inputs)

        for i in range(args.warmup):
            sample = inputs[i % n_samples : (i % n_samples) + 1]
            sess.run(None, {input_name: sample})

        latencies_ms: list[float] = []
        tracemalloc.start()
        try:
            for i in range(args.iters):
                sample = inputs[i % n_samples : (i % n_samples) + 1]
                t0 = time.perf_counter()
                sess.run(None, {input_name: sample})
                t1 = time.perf_counter()
                latencies_ms.append((t1 - t0) * 1000.0)
            _, traced_peak_bytes = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        traced_mb = traced_peak_bytes / (1024.0 * 1024.0)
        rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        rss_mb = rss_kb / 1024.0
        peak_memory_mb = max(traced_mb, rss_mb)

        p50_ms = float(np.percentile(latencies_ms, 50))
        p95_ms = float(np.percentile(latencies_ms, 95))

        print(
            json.dumps(
                {
                    "p50_ms": round(p50_ms, 3),
                    "p95_ms": round(p95_ms, 3),
                    "peak_memory_mb": round(peak_memory_mb, 2),
                    "warmup_runs": args.warmup,
                    "benchmark_runs": args.iters,
                    "bench_version": BENCH_VERSION,
                }
            )
        )
        return 0
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__, "detail": str(exc)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
