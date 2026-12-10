from app.models import Job, JobCandidate
from app.optimizer.rank import select_winner


def _job(lat: int = 20, mem: int = 500, drop: float = 0.02) -> Job:
    return Job(
        id=1,
        owner_id=1,
        device_id=1,
        model_path="m.onnx",
        limit_latency_ms=lat,
        limit_memory_mb=mem,
        limit_accuracy_drop=drop,
        status="running",
    )


def _cand(cid: int, recipe: str, status: str = "completed", lat: float = 10.0, mem: float = 100.0, drop: float = 0.0) -> JobCandidate:
    return JobCandidate(
        id=cid,
        job_id=1,
        recipe=recipe,
        status=status,
        latency_p50_ms=lat,
        memory_peak_mb=mem,
        accuracy_drop=drop,
    )


def test_winner_picks_fp32_when_it_fits() -> None:
    job = _job()
    cands = [
        _cand(1, "fp32", lat=18.0, mem=400.0, drop=0.0),
        _cand(2, "int8_k1", lat=10.0, mem=200.0, drop=0.005),
    ]
    winner = select_winner(job, cands)
    assert winner is not None and winner.recipe == "fp32"
    assert job.status == "succeeded"
    assert job.winner_candidate_id == 1
    assert job.winner_recipe == "fp32"


def test_winner_picks_first_int8_in_preference_order_when_fp32_exceeds() -> None:
    job = _job()
    cands = [
        _cand(1, "fp32", lat=35.0, mem=400.0, drop=0.0),
        _cand(2, "int8_full", lat=8.0, mem=150.0, drop=0.01),
        _cand(3, "int8_k2", lat=12.0, mem=200.0, drop=0.005),
        _cand(4, "int8_k1", lat=14.0, mem=220.0, drop=0.002),
    ]
    winner = select_winner(job, cands)
    assert winner is not None and winner.recipe == "int8_k1"
    assert job.status == "succeeded"
    assert job.winner_candidate_id == 4


def test_winner_returns_no_fit_when_none_meet_limits() -> None:
    job = _job(lat=10)
    cands = [
        _cand(1, "fp32", lat=25.0, mem=200.0, drop=0.0),
        _cand(2, "int8_full", lat=15.0, mem=100.0, drop=0.01),
    ]
    winner = select_winner(job, cands)
    assert winner is None
    assert job.status == "no_fit"
    assert job.winner_candidate_id is None
    assert "limit_latency_ms" in job.progress_label


def test_winner_returns_failed_when_all_failed_or_skipped() -> None:
    job = _job()
    cands = [
        _cand(1, "fp32", status="failed"),
        _cand(2, "int8_full", status="skipped"),
    ]
    winner = select_winner(job, cands)
    assert winner is None
    assert job.status == "failed"
    assert job.failure_reason == "all_candidates_failed"
