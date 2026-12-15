# Layer Sensitivity Scan Benchmark (P5b — Before)

## Method & Data

- **Model:** `mobilenetv2.onnx` (sha256 `1e27303b8ad70eb2580a95f272d96a5c098a1a945ab174d963b29a7b2b2acf69`, 53 quantizable layers: 52 `Conv` + 1 `Gemm`).
- **Dataset:** `imagenetv2_mobilenetv2_256.npz` (real ImageNetV2 labels; images `0:50` calibration, `50:150` eval, `baseline_acc = 0.72`).
- **Whole-job (`job`) mode:** Mirrors `runner.py` (baseline `measure_top1_top5` -> `run_sensitivity_scan` -> `EXECUTION_ORDER` `build_candidate` + `measure_top1_top5`, reusing fp32 baseline). Excludes DB writes, dataset unzip/decode, and Pi-side latency measurement.
- **CPU sets:** Full laptop (`0..15`, 16 logical CPUs) and 4-CPU pinned (`0,2,4,6`, 4 distinct physical P-cores).

## Before (`main` `601f870`, sequential)

### 16 CPUs (`before-real`)
- **Scan mode (`workers=1`):** median **82.505 s** (min 81.919 s, max 85.448 s), peak RSS **337.9 MB**, valid: **yes**
- **Whole-job mode (`workers=1`):** median **90.679 s** (min 90.471 s, max 91.930 s), scan share **91.4%**, peak RSS **351.8 MB**, valid: **yes**
- **Phase breakdown (53 layers sequential):**
  - Calibration (derived): **51.994 s** (**68.1%**)
  - Rewrite (with cache): **2.855 s** (**3.7%**)
  - Accuracy test: **21.489 s** (**28.2%**)
  - Cache build once: **0.938 s** -> projected calibrate-once sequential: **25.283 s** (vs 76.339 s)

### 4 CPUs (`0,2,4,6`, `before-real-4cpu`)
- **Scan mode (`workers=1`):** median **86.289 s** (min 84.426 s, max 87.359 s), peak RSS **334.7 MB**, valid: **yes**
- **Whole-job mode (`workers=1`):** median **99.190 s** (min 97.434 s, max 104.248 s), scan share **87.6%**, peak RSS **347.9 MB**, valid: **yes**
- **Phase breakdown (53 layers sequential):**
  - Calibration (derived): **54.991 s** (**67.7%**)
  - Rewrite (with cache): **3.116 s** (**3.8%**)
  - Accuracy test: **23.093 s** (**28.4%**)
  - Cache build once: **0.753 s** -> projected calibrate-once sequential: **26.963 s** (vs 81.201 s)
