import asyncio
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import desc, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.logs import job_id_var
from app.models import Job, JobCandidate, Report
from app.optimizer.calibration import prepare_calibration_cache
from app.optimizer.dataset import (
    DatasetCalibrationError,
    DatasetEvalError,
    load_and_validate_dataset,
)
from app.optimizer.evaluate import measure_top1_top5
from app.optimizer.gate import gate_candidate
from app.optimizer.inputs import save_samples_cache
from app.optimizer.job_events import log_job_finished
from app.optimizer.quantize import (
    EXECUTION_ORDER,
    MENU,
    build_candidate,
    check_unquantizable_op,
)
from app.optimizer.rank import finalize_if_done
from app.optimizer.sensitivity import run_sensitivity_scan
from app.storage import job_artifact_path, safe_unlink

# Progress is counted in steps: 3 steps before candidates (dataset validation,
# baseline accuracy, sensitivity scan), then one step per candidate in MENU.
PROGRESS_STAGES_BEFORE_CANDIDATES = 3  # fixed stages: dataset validation, baseline fp32, sensitivity scan


async def _is_cancelled(session_maker: async_sessionmaker[AsyncSession], job_id: int) -> bool:
    async with session_maker() as db:
        status = (
            await db.execute(select(Job.status).where(Job.id == job_id))
        ).scalar_one_or_none()
        return status == "cancelled"


async def _get_device_ram_mb(db: AsyncSession, device_id: int) -> float | None:
    report = (
        await db.execute(
            select(Report)
            .where(Report.device_id == device_id)
            .order_by(desc(Report.created_at), desc(Report.id))
            .limit(1)
        )
    ).scalar_one_or_none()
    if report is None or not isinstance(report.body, dict):
        return None
    return report.body.get("device", {}).get("ram_available_mb")


async def _ensure_candidates(db: AsyncSession, job_id: int) -> dict[str, JobCandidate]:
    for recipe in MENU:
        stmt = (
            pg_insert(JobCandidate)
            .values(job_id=job_id, recipe=recipe, status="pending")
            .on_conflict_do_nothing(index_elements=["job_id", "recipe"])
        )
        await db.execute(stmt)
    await db.commit()
    rows = (
        await db.execute(select(JobCandidate).where(JobCandidate.job_id == job_id))
    ).scalars().all()
    return {row.recipe: row for row in rows}


async def _handle_cancellation(
    session_maker: async_sessionmaker[AsyncSession],
    job_id: int,
    in_flight_recipe: str | None = None,
) -> None:
    now = datetime.now(UTC)
    async with session_maker() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        job.finished_at = now
        job.progress_label = "cancelled by user"
        if in_flight_recipe is not None:
            cand = (
                await db.execute(
                    select(JobCandidate).where(
                        JobCandidate.job_id == job_id,
                        JobCandidate.recipe == in_flight_recipe,
                    )
                )
            ).scalar_one_or_none()
            if cand is not None and cand.status in ("pending", "running"):
                cand.status = "failed"
                cand.failure_reason = "cancelled_by_user"
                cand.finished_at = now
        await db.commit()


async def run_job(
    job_id: int,
    session_maker: async_sessionmaker[AsyncSession],
    artifact_dir: Path,
    await_device: bool = True,
) -> None:
    dataset_path_to_clean: str | None = None
    token = job_id_var.set(job_id)
    try:
        async with session_maker() as db:
            job = (
                await db.execute(select(Job).where(Job.id == job_id).with_for_update())
            ).scalar_one_or_none()
            if job is None or job.status in ("cancelled", "succeeded", "no_fit", "failed"):
                return
            dataset_path_to_clean = job.dataset_path
            model_path = Path(job.model_path)
            dataset_path = Path(job.dataset_path) if job.dataset_path else None
            preprocess_mode = job.preprocess_mode

            job.status = "running"
            job.progress_current = 0
            job.progress_total = PROGRESS_STAGES_BEFORE_CANDIDATES + len(MENU)
            job.progress_label = "validating dataset images"
            await db.commit()

            await _ensure_candidates(db, job_id)
            ram_available_mb = await _get_device_ram_mb(db, job.device_id)
            limit_accuracy_drop = job.limit_accuracy_drop

        if dataset_path is None or not dataset_path.exists():
            async with session_maker() as db:
                job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
                job.status = "failed"
                job.failure_reason = "Dataset file missing on disk"
                job.finished_at = datetime.now(UTC)
                cands = (
                    await db.execute(select(JobCandidate).where(JobCandidate.job_id == job_id))
                ).scalars().all()
                await db.commit()
                log_job_finished(job, cands)
            return

        # 1. Layer 3 dataset validation
        try:
            prepared = await asyncio.to_thread(
                load_and_validate_dataset, dataset_path, model_path, preprocess_mode
            )
        except (DatasetCalibrationError, DatasetEvalError) as exc:
            async with session_maker() as db:
                job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
                job.status = "failed"
                job.failure_reason = str(exc)
                job.progress_label = "dataset validation failed"
                job.finished_at = datetime.now(UTC)
                cands = (
                    await db.execute(select(JobCandidate).where(JobCandidate.job_id == job_id))
                ).scalars().all()
                await db.commit()
                log_job_finished(job, cands)
            return

        if await _is_cancelled(session_maker, job_id):
            await _handle_cancellation(session_maker, job_id, EXECUTION_ORDER[0])
            return

        # 2. Baseline fp32 accuracy + sensitivity scan
        async with session_maker() as db:
            job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
            job.progress_current = 1
            job.progress_label = "measuring baseline fp32 accuracy"
            await db.commit()

        baseline_acc, baseline_top5 = await asyncio.to_thread(
            measure_top1_top5, model_path, prepared.eval_samples, prepared.input_name
        )

        async with session_maker() as db:
            job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
            job.progress_current = 2
            job.progress_label = "running layer sensitivity scan"
            await db.commit()

        work_dir = artifact_dir / str(job_id)
        work_dir.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(save_samples_cache, work_dir, prepared.eval_samples)
        cache_path = work_dir / "calibration_ranges.json"
        try:
            await asyncio.to_thread(
                prepare_calibration_cache,
                model_path,
                prepared.cal_tensors,
                prepared.input_name,
                cache_path,
            )
            sensitivity = await asyncio.to_thread(
                run_sensitivity_scan,
                model_path,
                prepared.cal_tensors,
                prepared.eval_samples,
                prepared.input_name,
                baseline_acc,
                work_dir,
                calibration_cache=cache_path,
            )

            async with session_maker() as db:
                job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
                job.sensitivity_json = sensitivity
                job.progress_current = 3
                job.progress_label = "gating candidates"
                await db.commit()

            unquantizable_op = await asyncio.to_thread(check_unquantizable_op, model_path)
            input_size_bytes = model_path.stat().st_size if model_path.exists() else None

            # 3 & 4. Gate and execute candidates in EXECUTION_ORDER
            for idx, recipe in enumerate(EXECUTION_ORDER):
                if await _is_cancelled(session_maker, job_id):
                    await _handle_cancellation(session_maker, job_id, recipe)
                    return

                pre_skip = gate_candidate(
                    recipe=recipe,
                    artifact_size_bytes=input_size_bytes if recipe == "fp32" else None,
                    ram_available_mb=ram_available_mb,
                    unquantizable_op=unquantizable_op,
                )
                if pre_skip is not None:
                    async with session_maker() as db:
                        cand = (
                            await db.execute(
                                select(JobCandidate).where(
                                    JobCandidate.job_id == job_id,
                                    JobCandidate.recipe == recipe,
                                )
                            )
                        ).scalar_one()
                        cand.status = "skipped"
                        cand.skip_reason = pre_skip
                        cand.finished_at = datetime.now(UTC)
                        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
                        job.progress_current = 3 + idx + 1
                        await db.commit()
                    continue

                async with session_maker() as db:
                    cand = (
                        await db.execute(
                            select(JobCandidate).where(
                                JobCandidate.job_id == job_id,
                                JobCandidate.recipe == recipe,
                            )
                        )
                    ).scalar_one()
                    cand.status = "running"
                    job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
                    job.progress_label = f"building and measuring {recipe}"
                    await db.commit()

                if await _is_cancelled(session_maker, job_id):
                    await _handle_cancellation(session_maker, job_id, recipe)
                    return

                out_path = job_artifact_path(artifact_dir, job_id, f"{recipe}.onnx")
                try:
                    await asyncio.to_thread(
                        build_candidate,
                        recipe,
                        model_path,
                        out_path,
                        prepared.cal_tensors,
                        prepared.input_name,
                        sensitivity,
                        calibration_cache=cache_path,
                    )
                    post_skip = gate_candidate(
                        recipe=recipe,
                        artifact_size_bytes=out_path.stat().st_size,
                        ram_available_mb=ram_available_mb,
                        unquantizable_op=None,
                    )
                    if post_skip is not None:
                        safe_unlink(out_path)
                        async with session_maker() as db:
                            cand = (
                                await db.execute(
                                    select(JobCandidate).where(
                                        JobCandidate.job_id == job_id,
                                        JobCandidate.recipe == recipe,
                                    )
                                )
                            ).scalar_one()
                            cand.status = "skipped"
                            cand.skip_reason = post_skip
                            cand.finished_at = datetime.now(UTC)
                            job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
                            job.progress_current = 3 + idx + 1
                            await db.commit()
                        continue

                    if recipe == "fp32":
                        acc, top5 = baseline_acc, baseline_top5
                    else:
                        acc, top5 = await asyncio.to_thread(
                            measure_top1_top5, out_path, prepared.eval_samples, prepared.input_name
                        )
                    acc_drop = baseline_acc - acc

                    if await _is_cancelled(session_maker, job_id):
                        await _handle_cancellation(session_maker, job_id, recipe)
                        return

                    async with session_maker() as db:
                        cand = (
                            await db.execute(
                                select(JobCandidate).where(
                                    JobCandidate.job_id == job_id,
                                    JobCandidate.recipe == recipe,
                                )
                            )
                        ).scalar_one()
                        cand.artifact_path = str(out_path)
                        cand.accuracy = acc
                        cand.accuracy_top5 = top5
                        cand.accuracy_drop = acc_drop
                        if await_device:
                            cand.status = "pending"
                        else:
                            cand.status = "completed"
                            cand.finished_at = datetime.now(UTC)
                        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
                        job.progress_current = 3 + idx + 1
                        await db.commit()
                except Exception as exc:
                    safe_unlink(out_path)
                    async with session_maker() as db:
                        cand = (
                            await db.execute(
                                select(JobCandidate).where(
                                    JobCandidate.job_id == job_id,
                                    JobCandidate.recipe == recipe,
                                )
                            )
                        ).scalar_one()
                        cand.status = "failed"
                        cand.failure_reason = str(exc)
                        cand.finished_at = datetime.now(UTC)
                        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
                        job.progress_current = 3 + idx + 1
                        await db.commit()
        finally:
            safe_unlink(cache_path)

        # 5. Terminal status (or wait for device measurement)
        async with session_maker() as db:
            if await_device:
                job, cands, became_final = await finalize_if_done(db, job_id)
                if job is None or job.status == "cancelled":
                    return
                if not became_final and job.status == "running":
                    job.progress_label = "waiting for device measurement"
                await db.commit()
                if became_final:
                    log_job_finished(job, cands)
                return

            job = (
                await db.execute(select(Job).where(Job.id == job_id).with_for_update())
            ).scalar_one()
            if job.status == "cancelled":
                return
            cands = (
                await db.execute(select(JobCandidate).where(JobCandidate.job_id == job_id))
            ).scalars().all()

            completed = [c for c in cands if c.status == "completed"]
            fitting = [
                c
                for c in completed
                if c.accuracy_drop is not None and c.accuracy_drop <= limit_accuracy_drop
            ]
            if fitting:
                job.status = "succeeded"
                job.progress_label = "completed"
                if prepared.eval_warnings:
                    job.progress_label = f"completed ({len(prepared.eval_warnings)} eval image(s) skipped)"
            elif completed or any(c.status == "skipped" for c in cands):
                job.status = "no_fit"
                job.progress_label = (
                    f"no candidate met limit_accuracy_drop ({limit_accuracy_drop:.4f})"
                )
            else:
                job.status = "failed"
                job.failure_reason = "All candidates failed"
                job.progress_label = "failed"
            job.progress_current = job.progress_total
            job.finished_at = datetime.now(UTC)
            await db.commit()
            log_job_finished(job, cands)
    except Exception as exc:
        async with session_maker() as db:
            job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one_or_none()
            if job is not None and job.status not in ("cancelled", "succeeded", "no_fit", "failed"):
                job.status = "failed"
                job.failure_reason = str(exc)
                job.finished_at = datetime.now(UTC)
                cands = (
                    await db.execute(select(JobCandidate).where(JobCandidate.job_id == job_id))
                ).scalars().all()
                await db.commit()
                log_job_finished(job, cands)
    finally:
        safe_unlink(dataset_path_to_clean)
        async with session_maker() as db:
            job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one_or_none()
            if job is not None:
                job.dataset_path = None
                await db.commit()
        job_id_var.reset(token)
