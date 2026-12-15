from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

from httpx import AsyncClient
import onnx
from onnxruntime.quantization import QuantFormat, QuantType, quantize_static
import pytest

from app.optimizer.dataset import ListCalibrationDataReader, load_and_validate_dataset
from app.optimizer.evaluate import measure_accuracy
from app.optimizer.quantize import build_candidate
from app.optimizer.runner import run_job
from app.optimizer.sensitivity import (
    ScanContext,
    get_quantizable_nodes,
    resolve_scan_workers,
    run_sensitivity_scan,
    score_layer,
)
from tests.conftest import pair_device
from tests.scan_helpers import raise_on_conv2

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
TOY_MODEL = FIXTURES_DIR / "toy_cifar.onnx"
TOY_DATASET = FIXTURES_DIR / "toy_dataset.zip"


@pytest.fixture(scope="module")
def toy_inputs():
    prepared = load_and_validate_dataset(TOY_DATASET, TOY_MODEL)
    baseline_acc = measure_accuracy(TOY_MODEL, prepared.eval_samples, prepared.input_name)
    return prepared, baseline_acc


def _initializer_bytes(model_path: Path) -> tuple[list[str], dict[str, bytes], list[tuple[str, str]]]:
    model = onnx.load(str(model_path))
    names = [init.name for init in model.graph.initializer]
    data = {init.name: init.SerializeToString() for init in model.graph.initializer}
    nodes = [(n.name, n.op_type) for n in model.graph.node]
    return names, data, nodes


def _spy_calibrator(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls = [0]
    ort_quantize = sys.modules["onnxruntime.quantization.quantize"]
    orig = ort_quantize.create_calibrator

    def _wrapped(*args, **kwargs):
        calls[0] += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(ort_quantize, "create_calibrator", _wrapped)
    return calls


def test_t13_cache_gives_identical_quantized_model(toy_inputs, tmp_path: Path) -> None:
    from app.optimizer.calibration import prepare_calibration_cache

    prepared, _ = toy_inputs
    nodes = get_quantizable_nodes(TOY_MODEL)
    exclude = [name for name, _ in nodes if name != "conv2"]

    out_no_cache = tmp_path / "no_cache.onnx"
    quantize_static(
        model_input=str(TOY_MODEL),
        model_output=str(out_no_cache),
        calibration_data_reader=ListCalibrationDataReader(prepared.input_name, prepared.cal_tensors),
        quant_format=QuantFormat.QDQ,
        activation_type=QuantType.QInt8,
        weight_type=QuantType.QInt8,
        nodes_to_exclude=exclude,
    )

    cache_path = tmp_path / "ranges.json"
    prepare_calibration_cache(TOY_MODEL, prepared.cal_tensors, prepared.input_name, cache_path)

    out_with_cache = tmp_path / "with_cache.onnx"
    quantize_static(
        model_input=str(TOY_MODEL),
        model_output=str(out_with_cache),
        calibration_data_reader=None,  # type: ignore[arg-type]
        quant_format=QuantFormat.QDQ,
        activation_type=QuantType.QInt8,
        weight_type=QuantType.QInt8,
        nodes_to_exclude=exclude,
        calibration_cache_path=str(cache_path),
    )

    names_a, data_a, nodes_a = _initializer_bytes(out_no_cache)
    names_b, data_b, nodes_b = _initializer_bytes(out_with_cache)
    assert names_a == names_b
    assert data_a == data_b
    assert nodes_a == nodes_b


def test_t14_scan_with_cache_matches_old_per_layer_calibration(toy_inputs, tmp_path: Path) -> None:
    prepared, baseline_acc = toy_inputs
    nodes = get_quantizable_nodes(TOY_MODEL)
    all_names = [name for name, _ in nodes]

    reference: list[dict] = []
    for i, (node_name, op_type) in enumerate(nodes):
        exclude = [n for n in all_names if n != node_name]
        tmp_out = tmp_path / f"ref_{i}.onnx"
        quantize_static(
            model_input=str(TOY_MODEL),
            model_output=str(tmp_out),
            calibration_data_reader=ListCalibrationDataReader(
                prepared.input_name, prepared.cal_tensors
            ),
            quant_format=QuantFormat.QDQ,
            activation_type=QuantType.QInt8,
            weight_type=QuantType.QInt8,
            nodes_to_exclude=exclude,
        )
        acc = measure_accuracy(tmp_out, prepared.eval_samples, prepared.input_name)
        reference.append({"node": node_name, "op_type": op_type, "sensitivity": baseline_acc - acc})
    reference.sort(key=lambda r: (-r["sensitivity"], r["node"]))

    for w in (1, 2):
        w_dir = tmp_path / f"w{w}"
        w_dir.mkdir()
        got = run_sensitivity_scan(
            TOY_MODEL,
            prepared.cal_tensors,
            prepared.eval_samples,
            prepared.input_name,
            baseline_acc,
            w_dir,
            workers=w,
        )
        assert got == reference


def test_t15_calibration_runs_once_per_scan(
    toy_inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.optimizer.calibration import prepare_calibration_cache

    prepared, baseline_acc = toy_inputs
    calls = _spy_calibrator(monkeypatch)

    dir_a = tmp_path / "no_caller_cache"
    dir_a.mkdir()
    run_sensitivity_scan(
        TOY_MODEL,
        prepared.cal_tensors,
        prepared.eval_samples,
        prepared.input_name,
        baseline_acc,
        dir_a,
        workers=1,
    )
    assert calls[0] == 1

    calls[0] = 0
    cache_path = tmp_path / "caller_cache.json"
    prepare_calibration_cache(TOY_MODEL, prepared.cal_tensors, prepared.input_name, cache_path)
    assert calls[0] == 1

    calls[0] = 0
    dir_b = tmp_path / "with_caller_cache"
    dir_b.mkdir()
    run_sensitivity_scan(
        TOY_MODEL,
        prepared.cal_tensors,
        prepared.eval_samples,
        prepared.input_name,
        baseline_acc,
        dir_b,
        workers=1,
        calibration_cache=cache_path,
    )
    assert calls[0] == 0


def test_t16_missing_cache_raises_not_silent_zero(toy_inputs, tmp_path: Path) -> None:
    prepared, baseline_acc = toy_inputs
    missing_cache = tmp_path / "does_not_exist.json"
    ctx = ScanContext(
        model_path=TOY_MODEL,
        all_names=[n for n, _ in get_quantizable_nodes(TOY_MODEL)],
        cal_tensors=prepared.cal_tensors,
        eval_samples=prepared.eval_samples,
        input_name=prepared.input_name,
        baseline_acc=baseline_acc,
        work_dir=tmp_path,
        intra_op_threads=0,
        calibration_cache=missing_cache,
    )
    with pytest.raises(Exception):
        score_layer(ctx, 0, "conv1")
    assert not missing_cache.exists()


def test_t17_cache_ownership(toy_inputs, tmp_path: Path) -> None:
    from app.optimizer.calibration import prepare_calibration_cache

    prepared, baseline_acc = toy_inputs
    for w in (1, 2):
        owned_dir = tmp_path / f"owned_w{w}"
        owned_dir.mkdir()
        run_sensitivity_scan(
            TOY_MODEL,
            prepared.cal_tensors,
            prepared.eval_samples,
            prepared.input_name,
            baseline_acc,
            owned_dir,
            workers=w,
        )
        assert list(owned_dir.glob("*.json")) == []
        assert list(owned_dir.glob("_sensitivity_*")) == []
        assert list(owned_dir.glob("*-inferred.onnx")) == []

        caller_cache = tmp_path / f"caller_w{w}.json"
        prepare_calibration_cache(
            TOY_MODEL, prepared.cal_tensors, prepared.input_name, caller_cache
        )
        raw_before = caller_cache.read_bytes()
        mtime_before = caller_cache.stat().st_mtime_ns

        ext_dir = tmp_path / f"ext_w{w}"
        ext_dir.mkdir()
        run_sensitivity_scan(
            TOY_MODEL,
            prepared.cal_tensors,
            prepared.eval_samples,
            prepared.input_name,
            baseline_acc,
            ext_dir,
            workers=w,
            calibration_cache=caller_cache,
        )
        assert caller_cache.exists()
        assert caller_cache.read_bytes() == raw_before
        assert caller_cache.stat().st_mtime_ns == mtime_before


def test_t18_build_candidate_reuses_cache(
    toy_inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.optimizer.calibration import prepare_calibration_cache

    prepared, baseline_acc = toy_inputs
    ranking = run_sensitivity_scan(
        TOY_MODEL,
        prepared.cal_tensors,
        prepared.eval_samples,
        prepared.input_name,
        baseline_acc,
        tmp_path,
        workers=1,
    )

    cache_path = tmp_path / "cand_cache.json"
    prepare_calibration_cache(TOY_MODEL, prepared.cal_tensors, prepared.input_name, cache_path)

    calls = _spy_calibrator(monkeypatch)
    out_cached = tmp_path / "int8_k1_cached.onnx"
    build_candidate(
        "int8_k1",
        TOY_MODEL,
        out_cached,
        prepared.cal_tensors,
        prepared.input_name,
        ranking,
        calibration_cache=cache_path,
    )
    assert calls[0] == 0

    out_uncached = tmp_path / "int8_k1_uncached.onnx"
    build_candidate(
        "int8_k1",
        TOY_MODEL,
        out_uncached,
        prepared.cal_tensors,
        prepared.input_name,
        ranking,
    )
    assert calls[0] == 1

    names_a, data_a, _ = _initializer_bytes(out_cached)
    names_b, data_b, _ = _initializer_bytes(out_uncached)
    assert names_a == names_b
    assert data_a == data_b


def test_t19_failures_are_visible_value_unchanged(
    toy_inputs, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    prepared, baseline_acc = toy_inputs
    for w in (1, 2):
        caplog.clear()
        w_dir = tmp_path / f"fail_w{w}"
        w_dir.mkdir()
        with caplog.at_level(logging.INFO):
            res = run_sensitivity_scan(
                TOY_MODEL,
                prepared.cal_tensors,
                prepared.eval_samples,
                prepared.input_name,
                baseline_acc,
                w_dir,
                workers=w,
                score_fn=raise_on_conv2,
            )
        by_node = {r["node"]: r["sensitivity"] for r in res}
        assert by_node["conv2"] == 0.0
        assert any(
            "conv2" in rec.getMessage()
            for rec in caplog.records
            if rec.levelno >= logging.WARNING
        )
        assert any(
            "failed=1" in rec.getMessage()
            for rec in caplog.records
            if rec.levelno == logging.INFO
        )

    caplog.clear()
    ok_dir = tmp_path / "ok"
    ok_dir.mkdir()
    with caplog.at_level(logging.INFO):
        run_sensitivity_scan(
            TOY_MODEL,
            prepared.cal_tensors,
            prepared.eval_samples,
            prepared.input_name,
            baseline_acc,
            ok_dir,
            workers=1,
        )
    assert any(
        "failed=0" in rec.getMessage()
        for rec in caplog.records
        if rec.levelno == logging.INFO
    )


def test_t20_affinity_aware_core_count(
    toy_inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    prepared, baseline_acc = toy_inputs
    monkeypatch.delenv("EDGEMASON_SCAN_WORKERS", raising=False)
    monkeypatch.setattr(os, "process_cpu_count", lambda: 4)
    monkeypatch.setattr(os, "cpu_count", lambda: 16)

    assert resolve_scan_workers(None, 53) == 3

    with caplog.at_level(logging.INFO):
        run_sensitivity_scan(
            TOY_MODEL,
            prepared.cal_tensors,
            prepared.eval_samples,
            prepared.input_name,
            baseline_acc,
            tmp_path,
            workers=2,
        )
    assert any(
        "intra_op_threads=2" in rec.getMessage()
        for rec in caplog.records
        if rec.levelno == logging.INFO
    )


@pytest.mark.asyncio
async def test_t21_whole_job_calibrates_once_and_cleans_up(
    client: AsyncClient,
    app_instance,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EDGEMASON_SCAN_WORKERS", "1")
    calls = _spy_calibrator(monkeypatch)

    device_id, _ = await pair_device(client, "alice")
    m_resp = await client.post(
        "/api/v1/uploads/model",
        files={"file": ("toy_cifar.onnx", (FIXTURES_DIR / "toy_cifar.onnx").read_bytes(), "application/octet-stream")},
    )
    d_resp = await client.post(
        "/api/v1/uploads/dataset",
        files={"file": ("toy_dataset.zip", (FIXTURES_DIR / "toy_dataset.zip").read_bytes(), "application/zip")},
    )
    job_id = (
        await client.post(
            "/api/v1/jobs",
            json={
                "device_id": device_id,
                "model_upload_id": m_resp.json()["upload_id"],
                "dataset_upload_id": d_resp.json()["upload_id"],
                "limit_latency_ms": 20,
                "limit_memory_mb": 500,
                "limit_accuracy_drop": 0.05,
            },
        )
    ).json()["job_id"]

    await asyncio.create_task(
        run_job(job_id, app_instance.state.session_maker, app_instance.state.settings.artifact_dir, await_device=False)
    )

    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["status"] == "succeeded"
    assert calls[0] == 1
    work_dir = app_instance.state.settings.artifact_dir / str(job_id)
    assert not (work_dir / "calibration_ranges.json").exists()
