from __future__ import annotations

import argparse
from datetime import UTC, datetime
import inspect
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import threading
import time

import numpy as np
import onnxruntime as ort
import psutil

# Ensure `app` is importable when run as `uv run python scripts/bench_sensitivity.py` from `server/`.
SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.optimizer.evaluate import measure_accuracy, measure_top1_top5  # noqa: E402
from app.optimizer.quantize import EXECUTION_ORDER, build_candidate  # noqa: E402
from app.optimizer.sensitivity import run_sensitivity_scan  # noqa: E402


def _cpu_model() -> str:
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        for line in cpuinfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.lower().startswith("model name"):
                _, _, val = line.partition(":")
                return val.strip()
    return platform.processor() or "unknown"


def _git_sha() -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=SERVER_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()
    except Exception:
        return "unknown"


def _machine_info() -> dict:
    return {
        "cpu_model": _cpu_model(),
        "logical_cores": os.cpu_count() or 1,
        "total_ram_mb": round(psutil.virtual_memory().total / (1024 * 1024), 1),
        "python_version": platform.python_version(),
        "onnxruntime_version": ort.__version__,
        "git_sha": _git_sha(),
        "timestamp": datetime.now(UTC).isoformat(),
    }


def _load_samples_with_pseudo_labels(
    model_path: Path,
    samples_path: Path,
    cal_count: int,
) -> tuple[str, list[np.ndarray], list[tuple[np.ndarray, int]]]:
    arr = np.load(samples_path)
    sess = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
    input_name = sess.get_inputs()[0].name

    tensors: list[np.ndarray] = [arr[i : i + 1] for i in range(arr.shape[0])]
    eval_samples: list[tuple[np.ndarray, int]] = []
    for tensor in tensors:
        out = sess.run(None, {input_name: tensor})[0]
        flat = np.asarray(out).reshape(-1)
        label = int(flat[0] >= 0.5) if flat.size == 1 else int(np.argmax(flat))
        eval_samples.append((tensor, label))

    cal_tensors = tensors[:cal_count]
    return input_name, cal_tensors, eval_samples


class _MemorySampler:
    """Samples RSS of this process + recursive children every 50 ms."""

    def __init__(self, interval_s: float = 0.05) -> None:
        self._interval_s = interval_s
        self._stop = threading.Event()
        self._peak_bytes = 0
        self._proc = psutil.Process(os.getpid())
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _sample_once(self) -> int:
        total = 0
        try:
            total += self._proc.memory_info().rss
            for child in self._proc.children(recursive=True):
                try:
                    total += child.memory_info().rss
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
        return total

    def _run(self) -> None:
        while not self._stop.is_set():
            rss = self._sample_once()
            if rss > self._peak_bytes:
                self._peak_bytes = rss
            self._stop.wait(self._interval_s)

    def __enter__(self) -> _MemorySampler:
        self._peak_bytes = self._sample_once()
        self._thread.start()
        return self

    def __exit__(self, *args) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)

    @property
    def peak_mb(self) -> float:
        return round(self._peak_bytes / (1024 * 1024), 2)


def _compare_rankings(candidate: list[dict], reference: list[dict]) -> dict:
    identical = candidate == reference
    pos_diffs = sum(
        1
        for i in range(min(len(candidate), len(reference)))
        if candidate[i]["node"] != reference[i]["node"]
    ) + abs(len(candidate) - len(reference))

    ref_by_node = {r["node"]: r["sensitivity"] for r in reference}
    max_abs_diff = 0.0
    for r in candidate:
        if r["node"] in ref_by_node:
            diff = abs(r["sensitivity"] - ref_by_node[r["node"]])
            if diff > max_abs_diff:
                max_abs_diff = diff

    return {
        "identical": identical,
        "position_diffs": pos_diffs,
        "max_abs_sensitivity_diff": max_abs_diff,
    }


def _call_scan(
    *,
    has_workers_param: bool,
    model_path: Path,
    cal_tensors: list[np.ndarray],
    eval_samples: list[tuple[np.ndarray, int]],
    input_name: str,
    baseline_acc: float,
    work_dir: Path,
    workers: int,
) -> list[dict]:
    if has_workers_param:
        return run_sensitivity_scan(
            model_path,
            cal_tensors,
            eval_samples,
            input_name,
            baseline_acc,
            work_dir,
            workers=workers,
        )
    return run_sensitivity_scan(
        model_path,
        cal_tensors,
        eval_samples,
        input_name,
        baseline_acc,
        work_dir,
    )


def _run_whole_job(
    *,
    has_workers_param: bool,
    model_path: Path,
    cal_tensors: list[np.ndarray],
    eval_samples: list[tuple[np.ndarray, int]],
    input_name: str,
    work_dir: Path,
    workers: int,
) -> tuple[float, float, list[dict]]:
    t_job0 = time.perf_counter()
    baseline_acc, _ = measure_top1_top5(model_path, eval_samples, input_name)

    t_scan0 = time.perf_counter()
    sensitivity = _call_scan(
        has_workers_param=has_workers_param,
        model_path=model_path,
        cal_tensors=cal_tensors,
        eval_samples=eval_samples,
        input_name=input_name,
        baseline_acc=baseline_acc,
        work_dir=work_dir,
        workers=workers,
    )
    scan_elapsed = time.perf_counter() - t_scan0

    for recipe in EXECUTION_ORDER:
        out_path = work_dir / f"{recipe}.onnx"
        build_candidate(
            recipe,
            model_path,
            out_path,
            cal_tensors,
            input_name,
            sensitivity,
        )
        if recipe != "fp32":
            measure_top1_top5(out_path, eval_samples, input_name)
        out_path.unlink(missing_ok=True)

    job_elapsed = time.perf_counter() - t_job0
    return job_elapsed, scan_elapsed, sensitivity


def _bench_scan_mode(
    *,
    has_workers_param: bool,
    worker_counts: list[int],
    warmup: int,
    repeats: int,
    model_path: Path,
    cal_tensors: list[np.ndarray],
    eval_samples: list[tuple[np.ndarray, int]],
    input_name: str,
    baseline_acc: float,
) -> tuple[list[dict], list[dict] | None]:
    entries: list[dict] = []
    ref_ranking: list[dict] | None = None
    ref_median: float | None = None

    for w in worker_counts:
        print(f"[scan] workers={w}: warmup={warmup}, repeats={repeats}", flush=True)
        try:
            with tempfile.TemporaryDirectory(prefix=f"bench_scan_w{w}_") as td:
                work_dir = Path(td)
                for _ in range(warmup):
                    _call_scan(
                        has_workers_param=has_workers_param,
                        model_path=model_path,
                        cal_tensors=cal_tensors,
                        eval_samples=eval_samples,
                        input_name=input_name,
                        baseline_acc=baseline_acc,
                        work_dir=work_dir,
                        workers=w,
                    )

                timings: list[float] = []
                peak_mbs: list[float] = []
                last_ranking: list[dict] = []
                for r_idx in range(repeats):
                    with _MemorySampler() as mem:
                        t0 = time.perf_counter()
                        last_ranking = _call_scan(
                            has_workers_param=has_workers_param,
                            model_path=model_path,
                            cal_tensors=cal_tensors,
                            eval_samples=eval_samples,
                            input_name=input_name,
                            baseline_acc=baseline_acc,
                            work_dir=work_dir,
                            workers=w,
                        )
                        elapsed = time.perf_counter() - t0
                    timings.append(round(elapsed, 4))
                    peak_mbs.append(mem.peak_mb)
                    print(
                        f"  repeat {r_idx + 1}/{repeats}: {elapsed:.3f}s, peak RSS {mem.peak_mb:.1f} MB",
                        flush=True,
                    )

            med = round(statistics.median(timings), 4)
            if w == 1:
                ref_ranking = last_ranking
                ref_median = med

            entry: dict = {
                "workers": w,
                "timings_s": timings,
                "median_s": med,
                "min_s": min(timings),
                "max_s": max(timings),
                "peak_rss_mb_runs": peak_mbs,
                "peak_rss_mb": max(peak_mbs),
                "speedup": round(ref_median / med, 3) if ref_median else None,
            }
            if ref_ranking is not None:
                entry["ranking_equality"] = _compare_rankings(last_ranking, ref_ranking)
            if w == 1:
                entry["ranking"] = last_ranking
            entries.append(entry)
        except Exception as exc:
            print(f"  [scan] workers={w} failed: {type(exc).__name__}: {exc}", flush=True)
            entries.append(
                {
                    "workers": w,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )

    return entries, ref_ranking


def _bench_job_mode(
    *,
    has_workers_param: bool,
    worker_counts: list[int],
    warmup: int,
    repeats: int,
    model_path: Path,
    cal_tensors: list[np.ndarray],
    eval_samples: list[tuple[np.ndarray, int]],
    input_name: str,
) -> list[dict]:
    entries: list[dict] = []
    ref_ranking: list[dict] | None = None
    ref_median: float | None = None

    for w in worker_counts:
        print(f"[job] workers={w}: warmup={warmup}, repeats={repeats}", flush=True)
        try:
            with tempfile.TemporaryDirectory(prefix=f"bench_job_w{w}_") as td:
                work_dir = Path(td)
                for _ in range(warmup):
                    _run_whole_job(
                        has_workers_param=has_workers_param,
                        model_path=model_path,
                        cal_tensors=cal_tensors,
                        eval_samples=eval_samples,
                        input_name=input_name,
                        work_dir=work_dir,
                        workers=w,
                    )

                job_timings: list[float] = []
                scan_timings: list[float] = []
                peak_mbs: list[float] = []
                last_ranking: list[dict] = []
                for r_idx in range(repeats):
                    with _MemorySampler() as mem:
                        job_s, scan_s, last_ranking = _run_whole_job(
                            has_workers_param=has_workers_param,
                            model_path=model_path,
                            cal_tensors=cal_tensors,
                            eval_samples=eval_samples,
                            input_name=input_name,
                            work_dir=work_dir,
                            workers=w,
                        )
                    job_timings.append(round(job_s, 4))
                    scan_timings.append(round(scan_s, 4))
                    peak_mbs.append(mem.peak_mb)
                    print(
                        f"  repeat {r_idx + 1}/{repeats}: job={job_s:.3f}s (scan={scan_s:.3f}s), peak RSS {mem.peak_mb:.1f} MB",
                        flush=True,
                    )

            med = round(statistics.median(job_timings), 4)
            scan_med = round(statistics.median(scan_timings), 4)
            if w == 1:
                ref_ranking = last_ranking
                ref_median = med

            entry: dict = {
                "workers": w,
                "timings_s": job_timings,
                "scan_timings_s": scan_timings,
                "median_s": med,
                "scan_median_s": scan_med,
                "scan_share": round(scan_med / med, 4) if med > 0 else None,
                "min_s": min(job_timings),
                "max_s": max(job_timings),
                "peak_rss_mb_runs": peak_mbs,
                "peak_rss_mb": max(peak_mbs),
                "speedup": round(ref_median / med, 3) if ref_median else None,
            }
            if ref_ranking is not None:
                entry["ranking_equality"] = _compare_rankings(last_ranking, ref_ranking)
            entries.append(entry)
        except Exception as exc:
            print(f"  [job] workers={w} failed: {type(exc).__name__}: {exc}", flush=True)
            entries.append(
                {
                    "workers": w,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )

    return entries


def _format_table(entries: list[dict], *, include_scan_share: bool = False) -> list[str]:
    if include_scan_share:
        lines = [
            "| workers | median s | min s | max s | speedup | scan share | peak RSS MB | ranking identical |",
            "|---:|---:|---:|---:|---:|---:|---:|:---:|",
        ]
    else:
        lines = [
            "| workers | median s | min s | max s | speedup | peak RSS MB | ranking identical |",
            "|---:|---:|---:|---:|---:|---:|:---:|",
        ]

    for e in entries:
        w = e["workers"]
        if "error" in e:
            err = e["error"].replace("|", "/")
            if include_scan_share:
                lines.append(f"| {w} | ERROR: {err} | - | - | - | - | - | - |")
            else:
                lines.append(f"| {w} | ERROR: {err} | - | - | - | - | - |")
            continue

        sp = f"{e['speedup']:.2f}x" if e.get("speedup") is not None else "-"
        eq = e.get("ranking_equality", {})
        eq_str = "yes" if eq.get("identical") else f"no (diffs={eq.get('position_diffs')}, max_d={eq.get('max_abs_sensitivity_diff'):.2e})"
        if include_scan_share:
            share = f"{e['scan_share'] * 100:.1f}%" if e.get("scan_share") is not None else "-"
            lines.append(
                f"| {w} | {e['median_s']:.3f} | {e['min_s']:.3f} | {e['max_s']:.3f} | {sp} | {share} | {e['peak_rss_mb']:.1f} | {eq_str} |"
            )
        else:
            lines.append(
                f"| {w} | {e['median_s']:.3f} | {e['min_s']:.3f} | {e['max_s']:.3f} | {sp} | {e['peak_rss_mb']:.1f} | {eq_str} |"
            )
    return lines


def _write_markdown(
    md_path: Path,
    baseline_data: dict | None,
    parallel_data: dict | None,
) -> None:
    lines: list[str] = [
        "# Layer Sensitivity Scan Benchmark",
        "",
        "## Method & Caveats",
        "",
        "- **Model & samples:** `artifacts/2/input.onnx` (53 quantizable layers: 52 Conv + 1 Gemm) with 100 cached eval images `(100, 3, 224, 224)` and the first 50 images used for calibration.",
        "- **Pseudo-labels:** Job 2's original dataset zip is gone, so labels are the fp32 model's own top-1 predictions (`baseline_acc = 1.0`). The quantization + inference workload is identical to a real job, so timings are valid.",
        "- **Whole-job (`job`) mode:** Mirrors `runner.py` (`measure_top1_top5` baseline -> `run_sensitivity_scan` -> `EXECUTION_ORDER` `build_candidate` + `measure_top1_top5`, reusing fp32 baseline). Excludes DB writes, dataset unzip/decode, and Pi-side latency measurement.",
        "- **Memory:** Peak RSS sampled every 50 ms across the benchmark process and all recursive child processes.",
        "",
    ]

    for title, data in [("Baseline (sequential code)", baseline_data), ("Parallel (process pool)", parallel_data)]:
        if data is None:
            continue
        m = data["machine"]
        lines.extend(
            [
                f"## {title}",
                "",
                f"- **CPU:** {m['cpu_model']} ({m['logical_cores']} logical cores, {m['total_ram_mb']} MB RAM)",
                f"- **Runtime:** Python {m['python_version']}, onnxruntime {m['onnxruntime_version']}, commit `{m['git_sha'][:10]}`",
                "",
            ]
        )
        if data.get("scan"):
            lines.extend(["### Scan mode", ""])
            lines.extend(_format_table(data["scan"], include_scan_share=False))
            lines.append("")
        if data.get("job"):
            lines.extend(["### Whole-job mode", ""])
            lines.extend(_format_table(data["job"], include_scan_share=True))
            lines.append("")
        if data.get("baseline_comparison") is not None:
            bc = data["baseline_comparison"]
            lines.extend(
                [
                    "### Baseline vs Parallel (`workers=1`) ranking equality",
                    "",
                    f"- Identical: **{bc['identical']}** (position_diffs={bc['position_diffs']}, max_abs_sensitivity_diff={bc['max_abs_sensitivity_diff']})",
                    "",
                ]
            )

    md_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark layer sensitivity scan.")
    parser.add_argument("--model", type=Path, default=Path("../artifacts/2/input.onnx"))
    parser.add_argument(
        "--samples",
        type=Path,
        default=Path("../artifacts/2/_samples_cache/eval_tensors.npy"),
    )
    parser.add_argument("--cal-count", type=int, default=50)
    parser.add_argument("--workers", type=str, default="1,2,4,8,15")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--mode", choices=["scan", "job", "both"], default="both")
    parser.add_argument("--label", required=True, help="e.g. baseline or parallel")
    args = parser.parse_args()

    worker_counts = [int(x.strip()) for x in args.workers.split(",") if x.strip()]
    has_workers_param = "workers" in inspect.signature(run_sensitivity_scan).parameters
    if not has_workers_param and worker_counts != [1]:
        sys.exit(
            "Error: run_sensitivity_scan does not accept a 'workers' parameter yet; only '--workers 1' is allowed."
        )

    if not args.model.exists():
        sys.exit(f"Model not found: {args.model}")
    if not args.samples.exists():
        sys.exit(f"Samples not found: {args.samples}")

    input_name, cal_tensors, eval_samples = _load_samples_with_pseudo_labels(
        args.model, args.samples, args.cal_count
    )
    baseline_acc = measure_accuracy(args.model, eval_samples, input_name)

    scan_results: list[dict] = []
    scan_w1_ranking: list[dict] | None = None
    if args.mode in ("scan", "both"):
        scan_results, scan_w1_ranking = _bench_scan_mode(
            has_workers_param=has_workers_param,
            worker_counts=worker_counts,
            warmup=args.warmup,
            repeats=args.repeats,
            model_path=args.model,
            cal_tensors=cal_tensors,
            eval_samples=eval_samples,
            input_name=input_name,
            baseline_acc=baseline_acc,
        )

    job_results: list[dict] = []
    if args.mode in ("job", "both"):
        job_results = _bench_job_mode(
            has_workers_param=has_workers_param,
            worker_counts=worker_counts,
            warmup=args.warmup,
            repeats=args.repeats,
            model_path=args.model,
            cal_tensors=cal_tensors,
            eval_samples=eval_samples,
            input_name=input_name,
        )

    bench_dir = SERVER_ROOT / "benchmarks"
    bench_dir.mkdir(parents=True, exist_ok=True)
    baseline_json_path = bench_dir / "sensitivity-scan-baseline.json"

    baseline_comparison: dict | None = None
    if args.label != "baseline" and baseline_json_path.exists() and scan_w1_ranking is not None:
        base_payload = json.loads(baseline_json_path.read_text(encoding="utf-8"))
        base_scan_w1 = next((e for e in base_payload.get("scan", []) if e.get("workers") == 1), None)
        if base_scan_w1 and "ranking" in base_scan_w1:
            baseline_comparison = _compare_rankings(scan_w1_ranking, base_scan_w1["ranking"])

    payload = {
        "label": args.label,
        "machine": _machine_info(),
        "flags": {
            "model": str(args.model),
            "samples": str(args.samples),
            "cal_count": args.cal_count,
            "workers": worker_counts,
            "repeats": args.repeats,
            "warmup": args.warmup,
            "mode": args.mode,
        },
        "caveats": [
            "Pseudo-labels: fp32 model's own top-1 prediction per image (baseline_acc=1.0).",
            "Job mode excludes DB writes, dataset unzip/decode, and Pi-side latency measurement.",
        ],
        "scan": scan_results,
        "job": job_results,
        "baseline_comparison": baseline_comparison,
    }

    out_json = bench_dir / f"sensitivity-scan-{args.label}.json"
    out_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Wrote {out_json}", flush=True)

    baseline_data = (
        payload
        if args.label == "baseline"
        else (json.loads(baseline_json_path.read_text(encoding="utf-8")) if baseline_json_path.exists() else None)
    )
    parallel_data = payload if args.label == "parallel" else None
    md_path = bench_dir / "sensitivity-scan.md"
    _write_markdown(md_path, baseline_data, parallel_data)
    print(f"Wrote {md_path}", flush=True)


if __name__ == "__main__":
    main()
