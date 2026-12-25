# Layer Sensitivity Scan Benchmark

These numbers were measured when the scan ran on the server (`server/app/optimizer/`). The same code is now `edgemason_pipeline`, on the user's computer, and `runner.py` below is its `driver.py`. To run the script again, from `agent/assets/pipeline/`:

```bash
uv run --group dev --with psutil python scripts/bench_sensitivity.py --model <model.onnx> --samples <samples.npz> --label <name>
```

## 1. Method & Data

- **Model:** `mobilenetv2.onnx` (sha256 `1e27303b8ad70eb2580a95f272d96a5c098a1a945ab174d963b29a7b2b2acf69`, 53 quantizable layers: 52 `Conv` + 1 `Gemm`).
- **Dataset:** `imagenetv2_mobilenetv2_256.npz` (real ImageNetV2 labels; images `0:50` calibration, `50:150` eval, `baseline_acc = 0.58` top-1 / `0.84` top-5).
- **Whole-job (`job`) mode:** Mirrors `runner.py` (baseline `measure_top1_top5` → `prepare_calibration_cache` on after → `run_sensitivity_scan` → `EXECUTION_ORDER` `build_candidate` + `measure_top1_top5`, reusing fp32 baseline). Excludes DB writes, dataset unzip/decode, and Pi-side latency measurement.
- **CPU sets:**
  - **16 CPUs:** full laptop (`0..15`, i7-13620H, 10 physical cores / 16 logical CPUs, 15.7 GB RAM).
  - **4 CPUs:** `os.sched_setaffinity(0, {0, 2, 4, 6})` (four distinct physical P-cores, approximating the 4-core Oracle VM).
- **Runs:** 1 warm-up + 3 timed repeats per configuration; medians reported. All configurations had **0 failed layers** (`valid`).

---

## 2. Headline Table

| CPU set | Mode | Before (`main`, seq) | After (`w=1`) | After (best `w`) | Speedup (`w=1` vs before) | Speedup (best `w` vs before) |
|---|---|---:|---:|---:|---:|---:|
| 16 CPUs | Scan | 82.505 s | 16.536 s | 14.491 s (`w=8`) | 4.99x | **5.69x** |
| 16 CPUs | Whole job | 90.679 s | 26.535 s | 17.412 s (`w=8`) | 3.42x | **5.21x** |
| 4 CPUs (`0,2,4,6`) | Scan | 86.289 s | 24.145 s | 18.747 s (`w=3`) | 3.57x | **4.60x** |
| 4 CPUs (`0,2,4,6`) | Whole job | 99.190 s | 25.870 s | 21.272 s (`w=3`) | 3.83x | **4.66x** |

---

## 3. Full Tables

### 16 CPUs — Scan Mode
| workers | median s | min s | max s | speedup vs before | speedup vs after-w1 | peak RSS MB | ranking identical | valid |
|---:|---:|---:|---:|---:|---:|---:|:---:|:---:|
| 1 (before) | 82.505 | 80.039 | 90.925 | 1.00x | - | 430.1 | ref | yes |
| 1 (after) | 16.536 | 15.564 | 22.124 | 4.99x | 1.00x | 428.1 | yes | yes |
| 2 (after) | 19.003 | 16.722 | 19.227 | 4.34x | 0.87x | 880.2 | yes | yes |
| 4 (after) | 15.976 | 13.729 | 18.464 | 5.16x | 1.04x | 1360.9 | yes | yes |
| 8 (after) | 14.491 | 14.418 | 18.519 | **5.69x** | **1.14x** | 2262.2 | yes | yes |
| 15 (after) | 19.127 | 15.007 | 19.435 | 4.31x | 0.86x | 3800.1 | yes | yes |

### 16 CPUs — Whole-job Mode
| workers | median s | min s | max s | speedup vs before | speedup vs after-w1 | peak RSS MB | ranking identical | valid |
|---:|---:|---:|---:|---:|---:|---:|:---:|:---:|
| 1 (before) | 90.679 | 83.624 | 91.020 | 1.00x | - | 429.8 | ref | yes |
| 1 (after) | 26.535 | 21.465 | 26.640 | 3.42x | 1.00x | 452.5 | yes | yes |
| 2 (after) | 23.813 | 20.321 | 25.279 | 3.81x | 1.11x | 855.9 | yes | yes |
| 4 (after) | 21.697 | 16.853 | 22.676 | 4.18x | 1.22x | 1330.4 | yes | yes |
| 8 (after) | 17.412 | 16.722 | 24.264 | **5.21x** | **1.52x** | 2257.9 | yes | yes |
| 15 (after) | 20.678 | 18.997 | 22.547 | 4.39x | 1.28x | 3842.5 | yes | yes |

### 4 CPUs (`0,2,4,6`) — Scan Mode
| workers | median s | min s | max s | speedup vs before | speedup vs after-w1 | peak RSS MB | ranking identical | valid |
|---:|---:|---:|---:|---:|---:|---:|:---:|:---:|
| 1 (before) | 86.289 | 82.515 | 88.998 | 1.00x | - | 423.2 | ref | yes |
| 1 (after) | 24.145 | 19.101 | 28.794 | 3.57x | 1.00x | 427.8 | yes | yes |
| 2 (after) | 20.188 | 16.045 | 21.580 | 4.27x | 1.20x | 882.2 | yes | yes |
| 3 (after) | 18.747 | 17.832 | 20.449 | **4.60x** | **1.29x** | 1090.9 | yes | yes |

### 4 CPUs (`0,2,4,6`) — Whole-job Mode
| workers | median s | min s | max s | speedup vs before | speedup vs after-w1 | peak RSS MB | ranking identical | valid |
|---:|---:|---:|---:|---:|---:|---:|:---:|:---:|
| 1 (before) | 99.190 | 92.378 | 108.762 | 1.00x | - | 424.4 | ref | yes |
| 1 (after) | 25.870 | 23.018 | 26.836 | 3.83x | 1.00x | 454.7 | yes | yes |
| 2 (after) | 22.354 | 18.932 | 22.792 | 4.44x | 1.16x | 877.1 | yes | yes |
| 3 (after) | 21.272 | 19.393 | 21.486 | **4.66x** | **1.22x** | 1101.6 | yes | yes |

---

## 4. Phase Breakdown (53 layers, sequential)

| Run | Calibration (derived) | Rewrite (with cache) | Accuracy test | Cache build once | Today's pattern | Calibrate-once projected |
|---|---:|---:|---:|---:|---:|---:|
| 16 CPUs (before) | 51.994 s (68.1%) | 2.855 s (3.7%) | 21.489 s (28.2%) | 0.938 s | 76.339 s | 25.283 s |
| 16 CPUs (after) | 45.334 s (67.9%) | 2.732 s (4.1%) | 18.736 s (28.0%) | 0.827 s | 66.801 s | 22.294 s |
| 4 CPUs (before) | 54.991 s (67.7%) | 3.116 s (3.8%) | 23.093 s (28.4%) | 0.753 s | 81.201 s | 26.963 s |
| 4 CPUs (after) | 41.314 s (67.9%) | 2.697 s (4.4%) | 16.867 s (27.7%) | 0.769 s | 60.877 s | 20.333 s |

---

## 5. Candidate Accuracies (Before vs After)

Identical across every worker count (`1, 2, 4, 8, 15` on 16 CPUs; `1, 2, 3` on 4 CPUs):

| Recipe | Before Top-1 / Top-5 | After Top-1 / Top-5 | Match |
|---|---:|---:|:---:|
| `fp32` | 0.58 / 0.84 | 0.58 / 0.84 | exact |
| `int8_k1` | 0.49 / 0.77 | 0.49 / 0.77 | exact |
| `int8_k2` | 0.57 / 0.75 | 0.57 / 0.75 | exact |
| `int8_k4` | 0.53 / 0.82 | 0.53 / 0.82 | exact |
| `int8_full` | 0.48 / 0.79 | 0.48 / 0.79 | exact |

---

## 6. P5a History Note

In P5a (before calibration caching, using pseudo-labels), the process pool alone yielded **0.82–0.97x** in scan mode because `quantize_static` re-ran full-model calibration 53 times with ORT's uncapped thread pool. Caching calibration ranges once per job eliminated that 68% bottleneck.

---

## 7. Default-Workers Note (B5)

- **16 CPUs (`cores − 1 = 15`):** In scan mode, `workers=15` is **slower** than `workers=1` (19.127 s vs 16.536 s, **0.86x**); in whole-job mode it is **faster** than `workers=1` (20.678 s vs 26.535 s, **1.28x**), at **3800–3843 MB** peak RSS (vs 428–453 MB at `w=1` and 2258–2262 MB at `w=8`, which is the fastest at 14.491 s scan / 17.412 s job).
- **4 CPUs (`cores − 1 = 3`):** `workers=3` is **faster** than `workers=1` in both scan mode (18.747 s vs 24.145 s, **1.29x**) and whole-job mode (21.272 s vs 25.870 s, **1.22x**), at **1091–1102 MB** peak RSS (vs 428–455 MB at `w=1`).
