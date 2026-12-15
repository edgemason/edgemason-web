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

## Parallel (process pool)

- **CPU:** 13th Gen Intel(R) Core(TM) i7-13620H (16 logical cores, 15679.4 MB RAM)
- **Runtime:** Python 3.13.18, onnxruntime 1.32.0, commit `cc455189b3`

### Scan mode

| workers | median s | min s | max s | speedup | peak RSS MB | ranking identical |
|---:|---:|---:|---:|---:|---:|:---:|
| 1 | 62.352 | 61.817 | 66.856 | 1.00x | 338.0 | yes |
| 2 | 64.392 | 62.613 | 66.218 | 0.97x | 940.4 | yes |
| 4 | 76.067 | 71.416 | 79.850 | 0.82x | 1602.0 | yes |
| 8 | 75.095 | 73.271 | 78.463 | 0.83x | 2910.9 | yes |
| 15 | 76.311 | 69.644 | 82.497 | 0.82x | 4949.7 | yes |

### Whole-job mode

| workers | median s | min s | max s | speedup | scan share | peak RSS MB | ranking identical |
|---:|---:|---:|---:|---:|---:|---:|:---:|
| 1 | 68.995 | 68.840 | 74.267 | 1.00x | 92.3% | 354.6 | yes |
| 2 | 68.837 | 68.758 | 72.660 | 1.00x | 92.5% | 933.0 | yes |
| 4 | 74.447 | 74.322 | 79.193 | 0.93x | 92.7% | 1597.3 | yes |
| 8 | 75.762 | 73.871 | 79.349 | 0.91x | 92.1% | 2885.2 | yes |
| 15 | 72.563 | 72.088 | 76.983 | 0.95x | 92.8% | 4914.9 | yes |

### Baseline vs Parallel (`workers=1`) ranking equality

- Identical: **True** (position_diffs=0, max_abs_sensitivity_diff=0.0)
