from __future__ import annotations

import multiprocessing
import os
import signal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from edgemason_pipeline.sensitivity import ScanContext


def _in_child() -> bool:
    return multiprocessing.parent_process() is not None


def fake_score(ctx: ScanContext, index: int, node_name: str) -> float:
    return (index + 1) / 10


def report_process(ctx: ScanContext, index: int, node_name: str) -> float:
    return 1.0 if _in_child() else 0.0


def raise_on_conv2(ctx: ScanContext, index: int, node_name: str) -> float:
    if node_name == "conv2":
        raise ValueError("boom on conv2")
    return fake_score(ctx, index, node_name)


def crash_once_on_conv2(ctx: ScanContext, index: int, node_name: str) -> float:
    if node_name == "conv2" and _in_child():
        marker = ctx.work_dir / "crash_once.marker"
        if not marker.exists():
            marker.touch()
            os._exit(1)
    return fake_score(ctx, index, node_name)


def crash_in_child_on_conv2(ctx: ScanContext, index: int, node_name: str) -> float:
    if node_name == "conv2" and _in_child():
        os._exit(1)
    return fake_score(ctx, index, node_name)


def killed_once_on_conv2(ctx: ScanContext, index: int, node_name: str) -> float:
    """The system takes a worker's memory back with SIGKILL, once."""
    if node_name == "conv2" and _in_child():
        marker = ctx.work_dir / "killed_once.marker"
        if not marker.exists():
            marker.touch()
            os.kill(os.getpid(), signal.SIGKILL)  # this worker and no other process
    return fake_score(ctx, index, node_name)


def out_of_memory_on_conv2(ctx: ScanContext, index: int, node_name: str) -> float:
    if node_name == "conv2":
        raise MemoryError
    return fake_score(ctx, index, node_name)


def runtime_out_of_memory_on_conv2(ctx: ScanContext, index: int, node_name: str) -> float:
    """ONNX Runtime reports a failed allocation with an exception of its own."""
    if node_name == "conv2":
        raise RuntimeError("[ONNXRuntimeError] : 1 : FAIL : Failed to allocate memory for requested buffer of size 8")
    return fake_score(ctx, index, node_name)


def cannot_write_conv2(ctx: ScanContext, index: int, node_name: str) -> float:
    if node_name == "conv2":
        raise OSError(28, "No space left on device")
    return fake_score(ctx, index, node_name)
