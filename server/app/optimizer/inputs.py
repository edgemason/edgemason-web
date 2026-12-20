from pathlib import Path

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Job
from app.optimizer.dataset import load_and_validate_dataset

MAX_INPUTS_SAMPLES = 100  # part of the device inputs pack contract


def save_samples_cache(work_dir: Path, eval_samples: list[tuple[np.ndarray, int]]) -> Path:
    cache_dir = work_dir / "_samples_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    tensors = [t for t, _ in eval_samples[:MAX_INPUTS_SAMPLES]]
    packed = np.concatenate(tensors, axis=0).astype(np.float32)
    cache_path = cache_dir / "eval_tensors.npy"
    np.save(cache_path, packed)
    return cache_path


async def build_inputs_pack(
    job_id: int,
    session: AsyncSession,
    artifact_dir: Path,
) -> Path:
    job_dir = artifact_dir / str(job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    inputs_path = job_dir / "inputs.npy"
    if inputs_path.exists():
        return inputs_path

    job = (await session.execute(select(Job).where(Job.id == job_id))).scalar_one()

    if job.dataset_path and Path(job.dataset_path).exists():
        prepared = load_and_validate_dataset(Path(job.dataset_path), Path(job.model_path))
        tensors = [t for t, _ in prepared.eval_samples[:MAX_INPUTS_SAMPLES]]
        packed = np.concatenate(tensors, axis=0).astype(np.float32)
        np.save(inputs_path, packed)
        return inputs_path

    cache_path = job_dir / "_samples_cache" / "eval_tensors.npy"
    if cache_path.exists():
        packed = np.load(cache_path)
        np.save(inputs_path, packed.astype(np.float32))
        return inputs_path

    raise FileNotFoundError(f"Neither dataset.zip nor _samples_cache found for job {job_id}")
