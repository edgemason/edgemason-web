from __future__ import annotations

from collections.abc import Callable, Sequence
import concurrent.futures
from concurrent.futures.process import BrokenProcessPool
import ctypes
from dataclasses import dataclass
import logging
import multiprocessing
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import numpy as np
import onnx
from onnxruntime.quantization import QuantFormat, QuantType, quantize_static

from edgemason_pipeline.calibration import prepare_calibration_cache
from edgemason_pipeline.evaluate import measure_accuracy

logger = logging.getLogger(__name__)

QUANTIZABLE_OPS = {"Conv", "MatMul", "Gemm"}


@dataclass(frozen=True)
class ScanContext:
    model_path: Path
    all_names: list[str]
    cal_tensors: Sequence[np.ndarray]
    eval_samples: Sequence[tuple[np.ndarray, int]]
    input_name: str
    baseline_acc: float
    work_dir: Path
    intra_op_threads: int
    calibration_cache: Path


ScoreFn = Callable[[ScanContext, int, str], float]

_WORKER_CTX: ScanContext | None = None
_WORKER_SCORE_FN: ScoreFn | None = None


def _init_worker(ctx: ScanContext, score_fn: ScoreFn) -> None:
    global _WORKER_CTX, _WORKER_SCORE_FN
    _WORKER_CTX = ctx
    _WORKER_SCORE_FN = score_fn


def _run_layer_in_worker(index: int, node_name: str) -> float:
    assert _WORKER_CTX is not None and _WORKER_SCORE_FN is not None
    return _WORKER_SCORE_FN(_WORKER_CTX, index, node_name)


def get_quantizable_nodes(model_path: Path) -> list[tuple[str, str]]:
    """Returns [(node_name, op_type), ...] for quantizable layers."""
    model = onnx.load(str(model_path), load_external_data=False)
    nodes: list[tuple[str, str]] = []
    for node in model.graph.node:
        if node.op_type in QUANTIZABLE_OPS and node.name:
            nodes.append((node.name, node.op_type))
    return nodes


def tmp_path_for(work_dir: Path, index: int) -> Path:
    return work_dir / f"_sensitivity_tmp_{index}.onnx"


def score_layer(ctx: ScanContext, index: int, node_name: str) -> float:
    """Quantize a single layer to int8 using precomputed calibration ranges."""
    exclude = [n for n in ctx.all_names if n != node_name]
    tmp_in = ctx.work_dir / f"_sensitivity_in_{index}.onnx"
    tmp_inferred = ctx.work_dir / f"_sensitivity_in_{index}-inferred.onnx"
    tmp_out = tmp_path_for(ctx.work_dir, index)
    try:
        try:
            os.symlink(ctx.model_path.resolve(), tmp_in)
        except OSError:
            shutil.copy2(ctx.model_path, tmp_in)
        quantize_static(
            model_input=str(tmp_in),
            model_output=str(tmp_out),
            calibration_data_reader=None,  # type: ignore[arg-type]
            quant_format=QuantFormat.QDQ,
            activation_type=QuantType.QInt8,
            weight_type=QuantType.QInt8,
            nodes_to_exclude=exclude,
            calibration_cache_path=str(ctx.calibration_cache),
        )
        acc = measure_accuracy(
            tmp_out,
            ctx.eval_samples,
            ctx.input_name,
            intra_op_threads=ctx.intra_op_threads,
        )
        return ctx.baseline_acc - acc
    finally:
        tmp_in.unlink(missing_ok=True)
        tmp_inferred.unlink(missing_ok=True)
        tmp_out.unlink(missing_ok=True)


def _workers_from_env() -> int | None:
    raw = os.environ.get("EDGEMASON_SCAN_WORKERS", "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        logger.warning("Invalid EDGEMASON_SCAN_WORKERS=%r; using the default", raw[:50])
        return None
    return value


# Left to the rest of the computer when workers are counted.
_SPARE_BYTES = 512 * 1024 * 1024
# A worker holds Python with the libraries and several copies of the model. Measured: 160 MB
# for a 13 MB model and 400 MB for a 97 MB one; these give a margin over that.
_WORKER_BASE_BYTES = 200 * 1024 * 1024
_WORKER_BYTES_PER_MODEL_BYTE = 4


def parse_vm_stat(report: str) -> int:
    """Free memory from the output of macOS's vm_stat: pages that can be had without swapping."""
    page_size = int(re.search(r"page size of (\d+) bytes", report).group(1))
    pages = re.findall(r"^Pages (?:free|inactive|speculative):\s+(\d+)", report, re.MULTILINE)
    return page_size * sum(map(int, pages))


def available_memory() -> int | None:
    """Bytes that can be used now without swapping, or None when that cannot be told."""
    try:
        if sys.platform == "win32":

            class MemoryStatus(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                    (name, ctypes.c_ulonglong)
                    for name in ("total", "available", "total_page", "available_page",
                                 "total_virtual", "available_virtual", "available_extended")
                ]

            status = MemoryStatus(length=ctypes.sizeof(MemoryStatus))
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            return status.available
        if sys.platform == "darwin":
            report = subprocess.run(["vm_stat"], capture_output=True, text=True, check=True).stdout
            return parse_vm_stat(report)
        with open("/proc/meminfo", encoding="ascii") as meminfo:
            for line in meminfo:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        logger.warning("Could not read the free memory", exc_info=True)
    return None


def _default_workers(model_bytes: int | None) -> int:
    """One per CPU but one, and no more than the free memory holds."""
    workers = max(1, (os.process_cpu_count() or 1) - 1)
    free = None if model_bytes is None else available_memory()
    if free is None:
        return workers
    per_worker = _WORKER_BASE_BYTES + _WORKER_BYTES_PER_MODEL_BYTE * model_bytes
    return max(1, min(workers, (free - _SPARE_BYTES) // per_worker))


def resolve_scan_workers(requested: int | None, n_layers: int, model_bytes: int | None = None) -> int:
    """Resolve effective worker process count, clamped to [1, max(1, n_layers)]."""
    if requested is None:
        configured = _workers_from_env()
        val = configured if configured is not None else _default_workers(model_bytes)
    else:
        val = requested
    if val < 1:
        val = 1
    if n_layers == 0:
        return 1
    return min(val, n_layers)


def _score_sequential(
    indices: list[int],
    nodes: list[tuple[str, str]],
    ctx: ScanContext,
    score_fn: ScoreFn,
    results: dict[int, float],
    failed_nodes: list[str],
) -> None:
    for idx in indices:
        node_name = nodes[idx][0]
        try:
            results[idx] = score_fn(ctx, idx, node_name)
        except Exception as exc:
            err_type = type(exc).__name__
            logger.warning(f"Sensitivity scoring failed for layer {node_name} ({err_type}); recording 0.0")
            results[idx] = 0.0
            failed_nodes.append(node_name)


def _run_pool_attempt(
    indices: list[int],
    nodes: list[tuple[str, str]],
    ctx: ScanContext,
    score_fn: ScoreFn,
    max_workers: int,
    results: dict[int, float],
    failed_nodes: list[str],
) -> bool:
    """Run scoring tasks in a spawn ProcessPoolExecutor; return True if pool broke."""
    mp_ctx = multiprocessing.get_context("spawn")
    broke = False
    with concurrent.futures.ProcessPoolExecutor(
        max_workers=max_workers,
        mp_context=mp_ctx,
        initializer=_init_worker,
        initargs=(ctx, score_fn),
    ) as executor:
        future_to_idx: dict[concurrent.futures.Future[float], int] = {}
        try:
            for idx in indices:
                try:
                    fut = executor.submit(_run_layer_in_worker, idx, nodes[idx][0])
                except BrokenProcessPool:
                    broke = True
                    break
                future_to_idx[fut] = idx

            for fut in concurrent.futures.as_completed(future_to_idx):
                idx = future_to_idx[fut]
                node_name = nodes[idx][0]
                try:
                    results[idx] = fut.result()
                except BrokenProcessPool:
                    broke = True
                    break
                except Exception as exc:
                    err_type = type(exc).__name__
                    logger.warning(f"Sensitivity scoring failed for layer {node_name} ({err_type}); recording 0.0")
                    results[idx] = 0.0
                    failed_nodes.append(node_name)
        except BaseException:
            for fut in future_to_idx:
                fut.cancel()
            raise
        if broke:
            for fut in future_to_idx:
                fut.cancel()
    return broke


def run_sensitivity_scan(
    model_path: Path,
    cal_tensors: Sequence[np.ndarray],
    eval_samples: Sequence[tuple[np.ndarray, int]],
    input_name: str,
    baseline_acc: float,
    work_dir: Path,
    workers: int | None = None,
    *,
    score_fn: ScoreFn | None = None,
    calibration_cache: Path | None = None,
) -> list[dict]:
    """Score each quantizable layer's int8 sensitivity, optionally in a process pool.

    Any custom ``score_fn`` must be a module-level (picklable) callable under ``spawn``.
    """
    t0 = time.perf_counter()
    nodes = get_quantizable_nodes(model_path)
    if not nodes:
        return []

    w = resolve_scan_workers(workers, len(nodes), model_path.stat().st_size)
    fn = score_fn or score_layer
    cpu_count = os.process_cpu_count() or 1
    all_names = [name for name, _ in nodes]
    threads = 0 if w == 1 else max(1, cpu_count // w)

    start_method = "in-process" if w == 1 else "spawn"
    logger.info(f"Starting sensitivity scan: layers={len(nodes)} workers={w} intra_op_threads={threads} start_method={start_method}")

    own_cache = calibration_cache is None
    cache_path = (
        work_dir / "_sensitivity_calibration.json" if own_cache else calibration_cache
    )
    assert cache_path is not None

    results: dict[int, float] = {}
    failed_nodes: list[str] = []
    used_retry = False
    used_fallback = False

    try:
        if own_cache:
            prepare_calibration_cache(model_path, cal_tensors, input_name, cache_path)

        all_indices = list(range(len(nodes)))
        if w == 1:
            ctx = ScanContext(
                model_path=model_path,
                all_names=all_names,
                cal_tensors=cal_tensors,
                eval_samples=eval_samples,
                input_name=input_name,
                baseline_acc=baseline_acc,
                work_dir=work_dir,
                intra_op_threads=0,
                calibration_cache=cache_path,
            )
            _score_sequential(all_indices, nodes, ctx, fn, results, failed_nodes)
        else:
            ctx = ScanContext(
                model_path=model_path,
                all_names=all_names,
                cal_tensors=cal_tensors,
                eval_samples=eval_samples,
                input_name=input_name,
                baseline_acc=baseline_acc,
                work_dir=work_dir,
                intra_op_threads=threads,
                calibration_cache=cache_path,
            )
            broke = _run_pool_attempt(all_indices, nodes, ctx, fn, w, results, failed_nodes)
            missing = [i for i in all_indices if i not in results]
            if broke and missing:
                used_retry = True
                w2 = max(1, w // 2)
                threads2 = max(1, cpu_count // w2)
                logger.warning(f"sensitivity scan worker pool broke; retrying {len(missing)} layers with {w2} workers")
                ctx2 = ScanContext(
                    model_path=model_path,
                    all_names=all_names,
                    cal_tensors=cal_tensors,
                    eval_samples=eval_samples,
                    input_name=input_name,
                    baseline_acc=baseline_acc,
                    work_dir=work_dir,
                    intra_op_threads=threads2,
                    calibration_cache=cache_path,
                )
                broke2 = _run_pool_attempt(missing, nodes, ctx2, fn, w2, results, failed_nodes)
                still_missing = [i for i in missing if i not in results]
                if broke2 and still_missing:
                    used_fallback = True
                    logger.warning(f"sensitivity scan worker pool broke twice; finishing {len(still_missing)} layers sequentially")
                    ctx_seq = ScanContext(
                        model_path=model_path,
                        all_names=all_names,
                        cal_tensors=cal_tensors,
                        eval_samples=eval_samples,
                        input_name=input_name,
                        baseline_acc=baseline_acc,
                        work_dir=work_dir,
                        intra_op_threads=0,
                        calibration_cache=cache_path,
                    )
                    _score_sequential(
                        still_missing, nodes, ctx_seq, fn, results, failed_nodes
                    )
    finally:
        for pattern in ("_sensitivity_tmp*.onnx", "_sensitivity_in_*.onnx"):
            for tmp_file in work_dir.glob(pattern):
                tmp_file.unlink(missing_ok=True)
        if own_cache:
            cache_path.unlink(missing_ok=True)

    output = [
        {"node": name, "op_type": op_type, "sensitivity": results[i]}
        for i, (name, op_type) in enumerate(nodes)
    ]
    output.sort(key=lambda r: (-r["sensitivity"], r["node"]))

    duration_s = round(time.perf_counter() - t0, 3)
    if failed_nodes:
        logger.warning(f"Sensitivity scan had {len(failed_nodes)} failed layer(s): {', '.join(failed_nodes)}")
    logger.info(f"Finished sensitivity scan in {duration_s:.3f}s (failed={len(failed_nodes)}, retry={used_retry}, fallback={used_fallback})")
    return output
