from __future__ import annotations

import multiprocessing
import os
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
