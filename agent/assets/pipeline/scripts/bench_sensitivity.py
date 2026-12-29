from __future__ import annotations

import argparse
import os
import sys


def _preparse_cpus(argv: list[str]) -> list[int] | None:
    for i, arg in enumerate(argv):
        if arg == "--cpus" and i + 1 < len(argv):
            return [int(x.strip()) for x in argv[i + 1].split(",") if x.strip()]
        if arg.startswith("--cpus="):
            return [int(x.strip()) for x in arg.split("=", 1)[1].split(",") if x.strip()]
    return None


if __name__ == "__main__":
    _early_cpus = _preparse_cpus(sys.argv[1:])
    if _early_cpus is not None:
        os.sched_setaffinity(0, set(_early_cpus))

from datetime import UTC, datetime  # noqa: E402
import hashlib  # noqa: E402
import inspect  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
from pathlib import Path  # noqa: E402
import platform  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import statistics  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

import numpy as np  # noqa: E402
import onnxruntime as ort  # noqa: E402
from onnxruntime.quantization import QuantFormat, QuantType, quantize_static  # noqa: E402
import psutil  # noqa: E402

PIPELINE_ROOT = Path(__file__).resolve().parents[1]
if str(PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(PIPELINE_ROOT))

from edgemason_pipeline.dataset import TensorCalibrationDataReader  # noqa: E402
from edgemason_pipeline.evaluate import measure_accuracy, measure_top1_top5  # noqa: E402
from edgemason_pipeline.quantize import EXECUTION_ORDER, build_candidate  # noqa: E402
from edgemason_pipeline.sensitivity import (  # noqa: E402
    get_quantizable_nodes,
    run_sensitivity_scan,
)

try:
    from edgemason_pipeline.calibration import prepare_calibration_cache  # noqa: E402

    HAS_CALIBRATION_MOD = True
except ImportError:
    prepare_calibration_cache = None  # type: ignore[assignment]
    HAS_CALIBRATION_MOD = False


class _FailedLayerHandler(logging.Handler):
    """Captures failed-layer warnings emitted by edgemason_pipeline.sensitivity."""

    _PATTERN = re.compile(r"Sensitivity scoring failed for layer (\S+)")

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.failed_nodes: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        m = self._PATTERN.search(msg)
        if m:
            self.failed_nodes.append(m.group(1))

    def reset(self) -> None:
        self.failed_nodes.clear()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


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
            cwd=PIPELINE_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()
    except Exception:
        return "unknown"


def _machine_info() -> dict:
    proc_cpus = os.process_cpu_count() or 1
    affinity = sorted(os.sched_getaffinity(0))
    return {
        "cpu_model": _cpu_model(),
        "logical_cores": os.cpu_count() or 1,
        "process_cpu_count": proc_cpus,
        "cpu_affinity": affinity,
        "default_scan_workers": max(1, proc_cpus - 1),
        "total_ram_mb": round(psutil.virtual_memory().total / (1024 * 1024), 1),
        "python_version": platform.python_version(),
        "onnxruntime_version": ort.__version__,
        "git_sha": _git_sha(),
        "timestamp": datetime.now(UTC).isoformat(),
    }


def _load_samples(
    model_path: Path,
    samples_path: Path,
    cal_count: int,
    eval_count: int,
) -> tuple[str, list[np.ndarray], list[tuple[np.ndarray, int]], str]:
    sess = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
    input_name = sess.get_inputs()[0].name

    if samples_path.suffix == ".npz":
        data = np.load(samples_path)
        inputs = data["inputs"]
        labels = data["labels"]
        if len(inputs) < cal_count + eval_count:
            sys.exit(
                f"Error: {samples_path} has {len(inputs)} images, need at least {cal_count + eval_count}"
            )
        cal_tensors = [inputs[i : i + 1] for i in range(cal_count)]
        eval_samples = [
            (inputs[i : i + 1], int(labels[i]))
            for i in range(cal_count, cal_count + eval_count)
        ]
        return input_name, cal_tensors, eval_samples, "real_labels"

    arr = np.load(samples_path)
    if len(arr) < cal_count:
        sys.exit(f"Error: {samples_path} has {len(arr)} images, need at least {cal_count}")
    tensors = [arr[i : i + 1] for i in range(arr.shape[0])]
    eval_samples = []
    for tensor in tensors:
        out = sess.run(None, {input_name: tensor})[0]
        flat = np.asarray(out).reshape(-1)
        label = int(flat[0] >= 0.5) if flat.size == 1 else int(np.argmax(flat))
        eval_samples.append((tensor, label))
    return input_name, tensors[:cal_count], eval_samples, "pseudo_labels"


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


def _compare_candidate_accs(
    candidate_accs: dict[str, dict], ref_accs: dict[str, dict]
) -> dict:
    diffs: dict[str, dict] = {}
    exact_match = True
    for recipe in EXECUTION_ORDER:
        c = candidate_accs.get(recipe)
        r = ref_accs.get(recipe)
        if c != r:
            exact_match = False
            diffs[recipe] = {"candidate": c, "reference": r}
    return {"exact_match": exact_match, "diffs": diffs}


def _call_scan(
    *,
    has_workers: bool,
    model_path: Path,
    cal_tensors: list[np.ndarray],
    eval_samples: list[tuple[np.ndarray, int]],
    input_name: str,
    baseline_acc: float,
    work_dir: Path,
    workers: int,
    calibration_cache: Path | None = None,
    has_scan_cache: bool = False,
) -> list[dict]:
    kwargs: dict = {}
    if has_workers:
        kwargs["workers"] = workers
    if has_scan_cache and calibration_cache is not None:
        kwargs["calibration_cache"] = calibration_cache
    return run_sensitivity_scan(
        model_path,
        cal_tensors,
        eval_samples,
        input_name,
        baseline_acc,
        work_dir,
        **kwargs,
    )


def _run_whole_job(
    *,
    has_workers: bool,
    has_scan_cache: bool,
    has_build_cache: bool,
    model_path: Path,
    cal_tensors: list[np.ndarray],
    eval_samples: list[tuple[np.ndarray, int]],
    input_name: str,
    work_dir: Path,
    workers: int,
) -> tuple[float, float, list[dict], dict[str, dict]]:
    t_job0 = time.perf_counter()
    baseline_acc, baseline_top5 = measure_top1_top5(model_path, eval_samples, input_name)

    cache_path: Path | None = None
    if HAS_CALIBRATION_MOD and prepare_calibration_cache is not None and has_scan_cache and has_build_cache:
        cache_path = work_dir / "calibration_ranges.json"
        prepare_calibration_cache(model_path, cal_tensors, input_name, cache_path)

    try:
        t_scan0 = time.perf_counter()
        sensitivity = _call_scan(
            has_workers=has_workers,
            model_path=model_path,
            cal_tensors=cal_tensors,
            eval_samples=eval_samples,
            input_name=input_name,
            baseline_acc=baseline_acc,
            work_dir=work_dir,
            workers=workers,
            calibration_cache=cache_path,
            has_scan_cache=has_scan_cache,
        )
        scan_elapsed = time.perf_counter() - t_scan0

        candidate_accs: dict[str, dict] = {}
        for recipe in EXECUTION_ORDER:
            out_path = work_dir / f"{recipe}.onnx"
            if has_build_cache and cache_path is not None:
                build_candidate(
                    recipe,
                    model_path,
                    out_path,
                    cal_tensors,
                    input_name,
                    sensitivity,
                    calibration_cache=cache_path,
                )
            else:
                build_candidate(
                    recipe,
                    model_path,
                    out_path,
                    cal_tensors,
                    input_name,
                    sensitivity,
                )
            if recipe == "fp32":
                candidate_accs[recipe] = {"top1": baseline_acc, "top5": baseline_top5}
            else:
                t1, t5 = measure_top1_top5(out_path, eval_samples, input_name)
                candidate_accs[recipe] = {"top1": t1, "top5": t5}
            out_path.unlink(missing_ok=True)
    finally:
        if cache_path is not None:
            cache_path.unlink(missing_ok=True)

    job_elapsed = time.perf_counter() - t_job0
    return job_elapsed, scan_elapsed, sensitivity, candidate_accs


def _bench_scan_mode(
    *,
    has_workers: bool,
    worker_counts: list[int],
    warmup: int,
    repeats: int,
    model_path: Path,
    cal_tensors: list[np.ndarray],
    eval_samples: list[tuple[np.ndarray, int]],
    input_name: str,
    baseline_acc: float,
    fail_handler: _FailedLayerHandler,
) -> tuple[list[dict], dict[int, list[dict]]]:
    entries: list[dict] = []
    rankings_by_w: dict[int, list[dict]] = {}
    ref_ranking: list[dict] | None = None
    ref_median: float | None = None

    for w in worker_counts:
        print(f"[scan] workers={w}: warmup={warmup}, repeats={repeats}", flush=True)
        fail_handler.reset()
        try:
            with tempfile.TemporaryDirectory(prefix=f"bench_scan_w{w}_") as td:
                work_dir = Path(td)
                for _ in range(warmup):
                    _call_scan(
                        has_workers=has_workers,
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
                            has_workers=has_workers,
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

            failed = list(fail_handler.failed_nodes)
            valid = len(failed) == 0
            med = round(statistics.median(timings), 4)
            if w == 1:
                ref_ranking = last_ranking
                ref_median = med
            rankings_by_w[w] = last_ranking

            zero_nodes = [r["node"] for r in last_ranking if r["sensitivity"] == 0.0]
            entry: dict = {
                "workers": w,
                "valid": valid,
                "failed_layers": failed,
                "invalid_reason": (
                    f"INVALID ({len(failed)} failed: {', '.join(failed)})" if not valid else None
                ),
                "timings_s": timings,
                "median_s": med,
                "min_s": min(timings),
                "max_s": max(timings),
                "peak_rss_mb_runs": peak_mbs,
                "peak_rss_mb": max(peak_mbs),
                "speedup": round(ref_median / med, 3) if ref_median else None,
                "zero_sensitivity_nodes": zero_nodes,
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
                    "valid": False,
                    "invalid_reason": f"ERROR: {type(exc).__name__}: {exc}",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )

    return entries, rankings_by_w


def _bench_job_mode(
    *,
    has_workers: bool,
    has_scan_cache: bool,
    has_build_cache: bool,
    worker_counts: list[int],
    warmup: int,
    repeats: int,
    model_path: Path,
    cal_tensors: list[np.ndarray],
    eval_samples: list[tuple[np.ndarray, int]],
    input_name: str,
    fail_handler: _FailedLayerHandler,
) -> list[dict]:
    entries: list[dict] = []
    ref_ranking: list[dict] | None = None
    ref_median: float | None = None

    for w in worker_counts:
        print(f"[job] workers={w}: warmup={warmup}, repeats={repeats}", flush=True)
        fail_handler.reset()
        try:
            with tempfile.TemporaryDirectory(prefix=f"bench_job_w{w}_") as td:
                work_dir = Path(td)
                for _ in range(warmup):
                    _run_whole_job(
                        has_workers=has_workers,
                        has_scan_cache=has_scan_cache,
                        has_build_cache=has_build_cache,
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
                last_accs: dict[str, dict] = {}
                for r_idx in range(repeats):
                    with _MemorySampler() as mem:
                        job_s, scan_s, last_ranking, last_accs = _run_whole_job(
                            has_workers=has_workers,
                            has_scan_cache=has_scan_cache,
                            has_build_cache=has_build_cache,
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

            failed = list(fail_handler.failed_nodes)
            valid = len(failed) == 0
            med = round(statistics.median(job_timings), 4)
            scan_med = round(statistics.median(scan_timings), 4)
            if w == 1:
                ref_ranking = last_ranking
                ref_median = med

            entry: dict = {
                "workers": w,
                "valid": valid,
                "failed_layers": failed,
                "invalid_reason": (
                    f"INVALID ({len(failed)} failed: {', '.join(failed)})" if not valid else None
                ),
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
                "candidate_accuracies": last_accs,
            }
            if ref_ranking is not None:
                entry["ranking_equality"] = _compare_rankings(last_ranking, ref_ranking)
            if w == 1:
                entry["ranking"] = last_ranking
            entries.append(entry)
        except Exception as exc:
            print(f"  [job] workers={w} failed: {type(exc).__name__}: {exc}", flush=True)
            entries.append(
                {
                    "workers": w,
                    "valid": False,
                    "invalid_reason": f"ERROR: {type(exc).__name__}: {exc}",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )

    return entries


def _run_phase_breakdown(
    model_path: Path,
    cal_tensors: list[np.ndarray],
    eval_samples: list[tuple[np.ndarray, int]],
    input_name: str,
) -> dict:
    nodes = get_quantizable_nodes(model_path)
    all_names = [name for name, _ in nodes]
    print(f"[breakdown] running sequential 3-phase pass over {len(nodes)} layers...", flush=True)

    with tempfile.TemporaryDirectory(prefix="bench_breakdown_") as td:
        work_dir = Path(td)
        cache_file = work_dir / "breakdown_cache.json"
        cache_in = work_dir / "_bd_cache_in.onnx"
        cache_inferred = work_dir / "_bd_cache_in-inferred.onnx"
        cache_out = work_dir / "_bd_cache_out.onnx"
        try:
            try:
                os.symlink(model_path.resolve(), cache_in)
            except OSError:
                shutil.copy2(model_path, cache_in)
            t0 = time.perf_counter()
            quantize_static(
                model_input=str(cache_in),
                model_output=str(cache_out),
                calibration_data_reader=TensorCalibrationDataReader(input_name, cal_tensors),
                quant_format=QuantFormat.QDQ,
                activation_type=QuantType.QInt8,
                weight_type=QuantType.QInt8,
                nodes_to_exclude=all_names,
                calibration_cache_path=str(cache_file),
            )
            cache_build_s = time.perf_counter() - t0
        finally:
            cache_in.unlink(missing_ok=True)
            cache_inferred.unlink(missing_ok=True)
            cache_out.unlink(missing_ok=True)

        no_cache_times: list[float] = []
        with_cache_times: list[float] = []
        acc_times: list[float] = []

        for idx, (node_name, _) in enumerate(nodes):
            exclude = [n for n in all_names if n != node_name]
            tmp_in = work_dir / f"_bd_in_{idx}.onnx"
            tmp_inferred = work_dir / f"_bd_in_{idx}-inferred.onnx"
            tmp_out1 = work_dir / f"_bd_out1_{idx}.onnx"
            tmp_out2 = work_dir / f"_bd_out2_{idx}.onnx"
            try:
                try:
                    os.symlink(model_path.resolve(), tmp_in)
                except OSError:
                    shutil.copy2(model_path, tmp_in)

                t1 = time.perf_counter()
                quantize_static(
                    model_input=str(tmp_in),
                    model_output=str(tmp_out1),
                    calibration_data_reader=TensorCalibrationDataReader(input_name, cal_tensors),
                    quant_format=QuantFormat.QDQ,
                    activation_type=QuantType.QInt8,
                    weight_type=QuantType.QInt8,
                    nodes_to_exclude=exclude,
                )
                no_cache_times.append(time.perf_counter() - t1)

                t2 = time.perf_counter()
                quantize_static(
                    model_input=str(tmp_in),
                    model_output=str(tmp_out2),
                    calibration_data_reader=None,  # type: ignore[arg-type]
                    quant_format=QuantFormat.QDQ,
                    activation_type=QuantType.QInt8,
                    weight_type=QuantType.QInt8,
                    nodes_to_exclude=exclude,
                    calibration_cache_path=str(cache_file),
                )
                with_cache_times.append(time.perf_counter() - t2)

                t3 = time.perf_counter()
                measure_accuracy(tmp_out2, eval_samples, input_name)
                acc_times.append(time.perf_counter() - t3)
            finally:
                tmp_in.unlink(missing_ok=True)
                tmp_inferred.unlink(missing_ok=True)
                tmp_out1.unlink(missing_ok=True)
                tmp_out2.unlink(missing_ok=True)

    n = len(nodes) or 1
    sum_no_cache = sum(no_cache_times)
    sum_rewrite = sum(with_cache_times)
    sum_cal = max(0.0, sum_no_cache - sum_rewrite)
    sum_acc = sum(acc_times)
    total_per_layer = sum_no_cache + sum_acc

    return {
        "n_layers": len(nodes),
        "cache_build_s": round(cache_build_s, 4),
        "totals_s": {
            "no_cache_quantize": round(sum_no_cache, 4),
            "calibration_derived": round(sum_cal, 4),
            "rewrite_with_cache": round(sum_rewrite, 4),
            "accuracy_test": round(sum_acc, 4),
            "todays_pattern_total": round(total_per_layer, 4),
            "calibrate_once_pattern_total": round(cache_build_s + sum_rewrite + sum_acc, 4),
        },
        "mean_per_layer_s": {
            "calibration_derived": round(sum_cal / n, 4),
            "rewrite_with_cache": round(sum_rewrite / n, 4),
            "accuracy_test": round(sum_acc / n, 4),
        },
        "share_of_per_layer_time": {
            "calibration": round(sum_cal / total_per_layer, 4) if total_per_layer > 0 else 0.0,
            "rewrite": round(sum_rewrite / total_per_layer, 4) if total_per_layer > 0 else 0.0,
            "accuracy_test": round(sum_acc / total_per_layer, 4) if total_per_layer > 0 else 0.0,
        },
    }


def _attach_reference_comparison(
    scan_rankings_by_w: dict[int, list[dict]],
    job_results: list[dict],
    ref_path: Path,
) -> dict:
    ref_payload = json.loads(ref_path.read_text(encoding="utf-8"))
    ref_scan_w1 = next((e for e in ref_payload.get("scan", []) if e.get("workers") == 1), None)
    ref_job_w1 = next((e for e in ref_payload.get("job", []) if e.get("workers") == 1), None)

    scan_vs_ref: dict[str, dict] = {}
    if ref_scan_w1 and "ranking" in ref_scan_w1:
        for w, ranking in scan_rankings_by_w.items():
            scan_vs_ref[str(w)] = _compare_rankings(ranking, ref_scan_w1["ranking"])

    job_vs_ref: dict[str, dict] = {}
    if ref_job_w1 and "candidate_accuracies" in ref_job_w1:
        for e in job_results:
            if "candidate_accuracies" in e:
                job_vs_ref[str(e["workers"])] = _compare_candidate_accs(
                    e["candidate_accuracies"], ref_job_w1["candidate_accuracies"]
                )

    return {
        "reference_path": str(ref_path),
        "reference_scan_w1_median_s": ref_scan_w1.get("median_s") if ref_scan_w1 else None,
        "reference_job_w1_median_s": ref_job_w1.get("median_s") if ref_job_w1 else None,
        "scan_rankings_vs_ref_w1": scan_vs_ref,
        "job_candidate_accs_vs_ref_w1": job_vs_ref,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark layer sensitivity scan.")
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--samples", type=Path, required=True)
    parser.add_argument("--cal-count", type=int, default=50)
    parser.add_argument("--eval-count", type=int, default=100)
    parser.add_argument("--workers", type=str, default="1,2,4,8,15")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--mode", choices=["scan", "job", "both"], default="both")
    parser.add_argument("--label", required=True)
    parser.add_argument("--cpus", type=str, default=None)
    parser.add_argument(
        "--breakdown",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    parser.add_argument("--reference", type=Path, default=None)
    parser.add_argument("--out-dir", type=Path, default=PIPELINE_ROOT / "benchmarks")
    args = parser.parse_args()

    scan_sig = inspect.signature(run_sensitivity_scan).parameters
    has_workers = "workers" in scan_sig
    has_scan_cache = "calibration_cache" in scan_sig
    build_sig = inspect.signature(build_candidate).parameters
    has_build_cache = "calibration_cache" in build_sig

    worker_counts = [int(x.strip()) for x in args.workers.split(",") if x.strip()]
    if not has_workers and worker_counts != [1]:
        sys.exit(
            "Error: run_sensitivity_scan does not accept a 'workers' parameter yet; only '--workers 1' is allowed."
        )

    if not args.model.exists():
        sys.exit(f"Model not found: {args.model}")
    if not args.samples.exists():
        sys.exit(f"Samples not found: {args.samples}")

    fail_handler = _FailedLayerHandler()
    sens_logger = logging.getLogger("edgemason_pipeline.sensitivity")
    sens_logger.addHandler(fail_handler)

    try:
        input_name, cal_tensors, eval_samples, label_mode = _load_samples(
            args.model, args.samples, args.cal_count, args.eval_count
        )
        baseline_acc = measure_accuracy(args.model, eval_samples, input_name)

        scan_results: list[dict] = []
        scan_rankings_by_w: dict[int, list[dict]] = {}
        if args.mode in ("scan", "both"):
            scan_results, scan_rankings_by_w = _bench_scan_mode(
                has_workers=has_workers,
                worker_counts=worker_counts,
                warmup=args.warmup,
                repeats=args.repeats,
                model_path=args.model,
                cal_tensors=cal_tensors,
                eval_samples=eval_samples,
                input_name=input_name,
                baseline_acc=baseline_acc,
                fail_handler=fail_handler,
            )

        job_results: list[dict] = []
        if args.mode in ("job", "both"):
            job_results = _bench_job_mode(
                has_workers=has_workers,
                has_scan_cache=has_scan_cache,
                has_build_cache=has_build_cache,
                worker_counts=worker_counts,
                warmup=args.warmup,
                repeats=args.repeats,
                model_path=args.model,
                cal_tensors=cal_tensors,
                eval_samples=eval_samples,
                input_name=input_name,
                fail_handler=fail_handler,
            )

        breakdown = (
            _run_phase_breakdown(args.model, cal_tensors, eval_samples, input_name)
            if args.breakdown
            else None
        )
    finally:
        sens_logger.removeHandler(fail_handler)

    ref_comparison: dict | None = None
    if args.reference is not None:
        if not args.reference.exists():
            sys.exit(f"Reference JSON not found: {args.reference}")
        ref_comparison = _attach_reference_comparison(scan_rankings_by_w, job_results, args.reference)

    any_invalid = any(not e.get("valid", False) for e in scan_results + job_results)

    payload = {
        "label": args.label,
        "any_invalid": any_invalid,
        "machine": _machine_info(),
        "inputs": {
            "model_path": str(args.model),
            "model_sha256": _sha256_file(args.model),
            "samples_path": str(args.samples),
            "samples_sha256": _sha256_file(args.samples),
            "label_mode": label_mode,
            "cal_count": args.cal_count,
            "eval_count": len(eval_samples),
            "baseline_acc": baseline_acc,
        },
        "flags": {
            "workers": worker_counts,
            "repeats": args.repeats,
            "warmup": args.warmup,
            "mode": args.mode,
            "cpus": args.cpus,
            "breakdown": args.breakdown,
            "reference": str(args.reference) if args.reference else None,
        },
        "scan": scan_results,
        "job": job_results,
        "breakdown": breakdown,
        "reference_comparison": ref_comparison,
    }

    args.out_dir.mkdir(parents=True, exist_ok=True)
    out_json = args.out_dir / f"sensitivity-scan-{args.label}.json"
    out_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Wrote {out_json}", flush=True)

    if any_invalid:
        sys.exit(1)


if __name__ == "__main__":
    main()
