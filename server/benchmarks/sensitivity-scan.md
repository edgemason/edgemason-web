# Layer Sensitivity Scan Benchmark

## Method & Caveats

- **Model & samples:** `artifacts/2/input.onnx` (53 quantizable layers: 52 Conv + 1 Gemm) with 100 cached eval images `(100, 3, 224, 224)` and the first 50 images used for calibration.
- **Pseudo-labels:** Job 2's original dataset zip is gone, so labels are the fp32 model's own top-1 predictions (`baseline_acc = 1.0`). The quantization + inference workload is identical to a real job, so timings are valid.
- **Whole-job (`job`) mode:** Mirrors `runner.py` (`measure_top1_top5` baseline -> `run_sensitivity_scan` -> `EXECUTION_ORDER` `build_candidate` + `measure_top1_top5`, reusing fp32 baseline). Excludes DB writes, dataset unzip/decode, and Pi-side latency measurement.
- **Memory:** Peak RSS sampled every 50 ms across the benchmark process and all recursive child processes.

## Baseline (sequential code)

- **CPU:** 13th Gen Intel(R) Core(TM) i7-13620H (16 logical cores, 15679.4 MB RAM)
- **Runtime:** Python 3.13.18, onnxruntime 1.32.0, commit `f8abeb1839`

### Scan mode

| workers | median s | min s | max s | speedup | peak RSS MB | ranking identical |
|---:|---:|---:|---:|---:|---:|:---:|
| 1 | 56.033 | 54.342 | 58.280 | 1.00x | 334.9 | yes |

### Whole-job mode

| workers | median s | min s | max s | speedup | scan share | peak RSS MB | ranking identical |
|---:|---:|---:|---:|---:|---:|---:|:---:|
| 1 | 67.545 | 65.065 | 67.666 | 1.00x | 92.3% | 338.3 | yes |
