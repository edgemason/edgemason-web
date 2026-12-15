from __future__ import annotations

from collections.abc import Callable
import concurrent.futures
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
import logging
import multiprocessing
import os
from pathlib import Path
import shutil
import time

import numpy as np
import onnx
from onnxruntime.quantization import QuantFormat, QuantType, quantize_static

from app.config import get_settings
from app.optimizer.dataset import ListCalibrationDataReader
from app.optimizer.evaluate import measure_accuracy

logger = logging.getLogger(__name__)

QUANTIZABLE_OPS = {"Conv", "MatMul", "Gemm"}


@dataclass(frozen=True)
class ScanContext:
    model_path: Path
    all_names: list[str]
    cal_tensors: list[np.ndarray]
    eval_samples: list[tuple[np.ndarray, int]]
    input_name: str
    baseline_acc: float
    work_dir: Path
    intra_op_threads: int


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
    """Quantize a single layer to int8 and return baseline_acc - quantized_acc."""
    exclude = [n for n in ctx.all_names if n != node_name]
    tmp_in = ctx.work_dir / f"_sensitivity_in_{index}.onnx"
    tmp_inferred = ctx.work_dir / f"_sensitivity_in_{index}-inferred.onnx"
    tmp_out = tmp_path_for(ctx.work_dir, index)
    reader = ListCalibrationDataReader(ctx.input_name, ctx.cal_tensors)
    try:
        try:
            os.symlink(ctx.model_path.resolve(), tmp_in)
        except OSError:
            shutil.copy2(ctx.model_path, tmp_in)
        quantize_static(
            model_input=str(tmp_in),
            model_output=str(tmp_out),
            calibration_data_reader=reader,
            quant_format=QuantFormat.QDQ,
            activation_type=QuantType.QInt8,
            weight_type=QuantType.QInt8,
            nodes_to_exclude=exclude,
        )
        acc = measure_accuracy(
            tmp_out,
            ctx.eval_samples,
            ctx.input_name,
            intra_op_threads=ctx.intra_op_threads,
        )
        return ctx.baseline_acc - acc
    except Exception:
        return 0.0
    finally:
        tmp_in.unlink(missing_ok=True)
        tmp_inferred.unlink(missing_ok=True)
        tmp_out.unlink(missing_ok=True)


def resolve_scan_workers(requested: int | None, n_layers: int) -> int:
    """Resolve effective worker process count, clamped to [1, max(1, n_layers)]."""
    if requested is None:
        configured = get_settings().scan_workers
        val = configured if configured is not None else max(1, (os.cpu_count() or 1) - 1)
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
) -> None:
    for idx in indices:
        node_name = nodes[idx][0]
        try:
            results[idx] = score_fn(ctx, idx, node_name)
        except Exception as exc:
            logger.warning(
                "Sensitivity scoring failed for layer %s (%s); recording 0.0",
                node_name,
                type(exc).__name__,
            )
            results[idx] = 0.0


def _run_pool_attempt(
    indices: list[int],
    nodes: list[tuple[str, str]],
    ctx: ScanContext,
    score_fn: ScoreFn,
    max_workers: int,
    results: dict[int, float],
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
                    logger.warning(
                        "Sensitivity scoring failed for layer %s (%s); recording 0.0",
                        node_name,
                        type(exc).__name__,
                    )
                    results[idx] = 0.0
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
    cal_tensors: list[np.ndarray],
    eval_samples: list[tuple[np.ndarray, int]],
    input_name: str,
    baseline_acc: float,
    work_dir: Path,
    workers: int | None = None,
    *,
    score_fn: ScoreFn | None = None,
) -> list[dict]:
    """Score each quantizable layer's int8 sensitivity, optionally in a process pool.

    Any custom ``score_fn`` must be a module-level (picklable) callable under ``spawn``.
    """
    t0 = time.perf_counter()
    nodes = get_quantizable_nodes(model_path)
    if not nodes:
        return []

    w = resolve_scan_workers(workers, len(nodes))
    fn = score_fn or score_layer
    cpu_count = os.cpu_count() or 1
    all_names = [name for name, _ in nodes]
    threads = 0 if w == 1 else max(1, cpu_count // w)

    logger.info(
        "Starting sensitivity scan: layers=%d workers=%d intra_op_threads=%d start_method=%s",
        len(nodes),
        w,
        threads,
        "in-process" if w == 1 else "spawn",
    )

    results: dict[int, float] = {}
    used_retry = False
    used_fallback = False

    try:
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
            )
            _score_sequential(all_indices, nodes, ctx, fn, results)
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
            )
            broke = _run_pool_attempt(all_indices, nodes, ctx, fn, w, results)
            missing = [i for i in all_indices if i not in results]
            if broke and missing:
                used_retry = True
                w2 = max(1, w // 2)
                threads2 = max(1, cpu_count // w2)
                logger.warning(
                    "sensitivity scan worker pool broke; retrying %d layers with %d workers",
                    len(missing),
                    w2,
                )
                ctx2 = ScanContext(
                    model_path=model_path,
                    all_names=all_names,
                    cal_tensors=cal_tensors,
                    eval_samples=eval_samples,
                    input_name=input_name,
                    baseline_acc=baseline_acc,
                    work_dir=work_dir,
                    intra_op_threads=threads2,
                )
                broke2 = _run_pool_attempt(missing, nodes, ctx2, fn, w2, results)
                still_missing = [i for i in missing if i not in results]
                if broke2 and still_missing:
                    used_fallback = True
                    logger.warning(
                        "sensitivity scan worker pool broke twice; finishing %d layers sequentially",
                        len(still_missing),
                    )
                    ctx_seq = ScanContext(
                        model_path=model_path,
                        all_names=all_names,
                        cal_tensors=cal_tensors,
                        eval_samples=eval_samples,
                        input_name=input_name,
                        baseline_acc=baseline_acc,
                        work_dir=work_dir,
                        intra_op_threads=0,
                    )
                    _score_sequential(still_missing, nodes, ctx_seq, fn, results)
    finally:
        for pattern in ("_sensitivity_tmp*.onnx", "_sensitivity_in_*.onnx"):
            for tmp_file in work_dir.glob(pattern):
                tmp_file.unlink(missing_ok=True)

    output = [
        {"node": name, "op_type": op_type, "sensitivity": results[i]}
        for i, (name, op_type) in enumerate(nodes)
    ]
    output.sort(key=lambda r: (-r["sensitivity"], r["node"]))

    logger.info(
        "Finished sensitivity scan in %.3fs (retry=%s, fallback=%s)",
        time.perf_counter() - t0,
        used_retry,
        used_fallback,
    )
    return output
