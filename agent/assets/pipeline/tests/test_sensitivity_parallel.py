from __future__ import annotations

import concurrent.futures
import logging
import os
from pathlib import Path

import pytest

from edgemason_pipeline import sensitivity as sens_mod
from edgemason_pipeline.dataset import load_and_validate_dataset
from edgemason_pipeline.evaluate import measure_accuracy, measure_top1_top5
from edgemason_pipeline.sensitivity import run_sensitivity_scan
from tests.scan_helpers import (
    crash_in_child_on_conv2,
    crash_once_on_conv2,
    fake_score,
    killed_once_on_conv2,
    raise_on_conv2,
    report_process,
)

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
TOY_MODEL = FIXTURES_DIR / "toy_cifar.onnx"
TOY_DATASET = FIXTURES_DIR / "toy_dataset.zip"


@pytest.fixture(scope="module")
def toy_inputs():
    prepared = load_and_validate_dataset(TOY_DATASET, TOY_MODEL, "zero_to_one")
    baseline_acc = measure_accuracy(TOY_MODEL, prepared.eval_samples, prepared.input_name)
    return prepared, baseline_acc


def test_t1_real_scorer_sequential_vs_parallel(toy_inputs, tmp_path: Path) -> None:
    prepared, baseline_acc = toy_inputs
    w1_dir = tmp_path / "w1"
    w3_dir = tmp_path / "w3"
    w1_dir.mkdir()
    w3_dir.mkdir()

    seq = run_sensitivity_scan(
        TOY_MODEL,
        prepared.cal_tensors,
        prepared.eval_samples,
        prepared.input_name,
        baseline_acc,
        w1_dir,
        workers=1,
    )
    par = run_sensitivity_scan(
        TOY_MODEL,
        prepared.cal_tensors,
        prepared.eval_samples,
        prepared.input_name,
        baseline_acc,
        w3_dir,
        workers=3,
    )
    assert seq == par


def test_t2_fake_scorer_any_worker_count(toy_inputs, tmp_path: Path) -> None:
    prepared, baseline_acc = toy_inputs
    results = []
    for w in (1, 2, 3):
        w_dir = tmp_path / f"w{w}"
        w_dir.mkdir()
        res = run_sensitivity_scan(
            TOY_MODEL,
            prepared.cal_tensors,
            prepared.eval_samples,
            prepared.input_name,
            baseline_acc,
            w_dir,
            workers=w,
            score_fn=fake_score,
        )
        results.append(res)

    assert results[0] == results[1] == results[2]
    assert results[0] == sorted(results[0], key=lambda r: (-r["sensitivity"], r["node"]))


def test_t3_sequential_runs_in_process(toy_inputs, tmp_path: Path) -> None:
    prepared, baseline_acc = toy_inputs
    res = run_sensitivity_scan(
        TOY_MODEL,
        prepared.cal_tensors,
        prepared.eval_samples,
        prepared.input_name,
        baseline_acc,
        tmp_path,
        workers=1,
        score_fn=report_process,
    )
    assert len(res) == 3
    assert all(r["sensitivity"] == 0.0 for r in res)


def test_t4_parallel_runs_in_children(toy_inputs, tmp_path: Path) -> None:
    prepared, baseline_acc = toy_inputs
    res = run_sensitivity_scan(
        TOY_MODEL,
        prepared.cal_tensors,
        prepared.eval_samples,
        prepared.input_name,
        baseline_acc,
        tmp_path,
        workers=3,
        score_fn=report_process,
    )
    assert len(res) == 3
    assert all(r["sensitivity"] == 1.0 for r in res)


def test_t5_task_exception_keeps_current_behaviour(
    toy_inputs, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    prepared, baseline_acc = toy_inputs
    with caplog.at_level(logging.WARNING):
        res = run_sensitivity_scan(
            TOY_MODEL,
            prepared.cal_tensors,
            prepared.eval_samples,
            prepared.input_name,
            baseline_acc,
            tmp_path,
            workers=3,
            score_fn=raise_on_conv2,
        )

    by_node = {r["node"]: r["sensitivity"] for r in res}
    assert by_node == {"conv1": 0.1, "conv2": 0.0, "fc": 0.3}
    assert any("conv2" in rec.getMessage() for rec in caplog.records if rec.levelno >= logging.WARNING)


def test_t6_broken_pool_retry_succeeds(
    toy_inputs, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    prepared, baseline_acc = toy_inputs
    with caplog.at_level(logging.WARNING):
        res = run_sensitivity_scan(
            TOY_MODEL,
            prepared.cal_tensors,
            prepared.eval_samples,
            prepared.input_name,
            baseline_acc,
            tmp_path,
            workers=3,
            score_fn=crash_once_on_conv2,
        )

    by_node = {r["node"]: r["sensitivity"] for r in res}
    assert by_node == {"conv1": 0.1, "conv2": 0.2, "fc": 0.3}
    assert any(
        "retrying" in rec.getMessage().lower()
        for rec in caplog.records
        if rec.levelno >= logging.WARNING
    )


@pytest.mark.skipif(os.name == "nt", reason="Windows has no SIGKILL")
def test_a_worker_killed_by_the_system_does_not_end_the_scan(toy_inputs, tmp_path: Path) -> None:
    prepared, baseline_acc = toy_inputs
    res = run_sensitivity_scan(
        TOY_MODEL,
        prepared.cal_tensors,
        prepared.eval_samples,
        prepared.input_name,
        baseline_acc,
        tmp_path,
        workers=2,
        score_fn=killed_once_on_conv2,
    )

    assert (tmp_path / "killed_once.marker").exists()
    assert {r["node"]: r["sensitivity"] for r in res} == {"conv1": 0.1, "conv2": 0.2, "fc": 0.3}


def test_t7_broken_twice_sequential_fallback(
    toy_inputs, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    prepared, baseline_acc = toy_inputs
    with caplog.at_level(logging.WARNING):
        res = run_sensitivity_scan(
            TOY_MODEL,
            prepared.cal_tensors,
            prepared.eval_samples,
            prepared.input_name,
            baseline_acc,
            tmp_path,
            workers=3,
            score_fn=crash_in_child_on_conv2,
        )

    by_node = {r["node"]: r["sensitivity"] for r in res}
    assert by_node == {"conv1": 0.1, "conv2": 0.2, "fc": 0.3}
    assert any(
        "finishing" in rec.getMessage().lower() and "sequentially" in rec.getMessage().lower()
        for rec in caplog.records
        if rec.levelno >= logging.WARNING
    )


def test_t8_temp_files_cleaned_and_distinct_paths(toy_inputs, tmp_path: Path) -> None:
    from edgemason_pipeline.sensitivity import tmp_path_for

    prepared, baseline_acc = toy_inputs
    run_sensitivity_scan(
        TOY_MODEL,
        prepared.cal_tensors,
        prepared.eval_samples,
        prepared.input_name,
        baseline_acc,
        tmp_path,
        workers=3,
    )
    assert list(tmp_path.glob("_sensitivity_tmp*.onnx")) == []
    assert list(tmp_path.glob("_sensitivity_calibration.json")) == []
    assert list(tmp_path.glob("*.json")) == []
    assert tmp_path_for(tmp_path, 0) != tmp_path_for(tmp_path, 1)


def test_t9_resolve_scan_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    from edgemason_pipeline.sensitivity import resolve_scan_workers

    monkeypatch.setattr(os, "process_cpu_count", lambda: 8)
    monkeypatch.delenv("EDGEMASON_SCAN_WORKERS", raising=False)

    assert resolve_scan_workers(None, 10, 0, 0) == 7
    assert resolve_scan_workers(None, 3, 0, 0) == 3
    assert resolve_scan_workers(0, 3, 0, 0) == 1
    assert resolve_scan_workers(99, 3, 0, 0) == 3
    assert resolve_scan_workers(None, 0, 0, 0) == 1

    monkeypatch.setenv("EDGEMASON_SCAN_WORKERS", "2")
    assert resolve_scan_workers(None, 10, 0, 0) == 2


def test_t10_scan_workers_env_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    from edgemason_pipeline.sensitivity import resolve_scan_workers

    monkeypatch.setattr(os, "process_cpu_count", lambda: 8)
    monkeypatch.setenv("EDGEMASON_SCAN_WORKERS", "4")
    assert resolve_scan_workers(None, 10, 0, 0) == 4

    for bad in ("abc", "0", "-2"):
        monkeypatch.setenv("EDGEMASON_SCAN_WORKERS", bad)
        assert resolve_scan_workers(None, 10, 0, 0) == 7


def test_t11_thread_budget_param(toy_inputs) -> None:
    prepared, _ = toy_inputs
    default_res = measure_top1_top5(TOY_MODEL, prepared.eval_samples, prepared.input_name)
    single_res = measure_top1_top5(
        TOY_MODEL, prepared.eval_samples, prepared.input_name, intra_op_threads=1
    )
    assert default_res == single_res


def test_t12_output_contract_and_empty_model(
    toy_inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared, baseline_acc = toy_inputs
    res = run_sensitivity_scan(
        TOY_MODEL,
        prepared.cal_tensors,
        prepared.eval_samples,
        prepared.input_name,
        baseline_acc,
        tmp_path,
        workers=2,
        score_fn=fake_score,
    )
    assert len(res) == 3
    for item in res:
        assert set(item.keys()) == {"node", "op_type", "sensitivity"}
    assert res == sorted(res, key=lambda r: (-r["sensitivity"], r["node"]))

    def _boom(*args, **kwargs):
        raise AssertionError("ProcessPoolExecutor should not be created for empty model")

    monkeypatch.setattr(sens_mod, "get_quantizable_nodes", lambda _path: [])
    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", _boom)
    assert (
        run_sensitivity_scan(
            TOY_MODEL,
            prepared.cal_tensors,
            prepared.eval_samples,
            prepared.input_name,
            baseline_acc,
            tmp_path,
            workers=3,
        )
        == []
    )
