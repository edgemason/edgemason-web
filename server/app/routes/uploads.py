import asyncio
from datetime import UTC, datetime, timedelta
import hashlib
import logging
from pathlib import Path, PurePosixPath
import secrets
import zipfile

from fastapi import APIRouter, Depends, Request
import onnx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.db import get_db
from app.errors import ProblemError, rate_limited
from app.logs import log_event
from app.models import Artifact, User
from app.ratelimit import check, user_key
from app.storage import safe_unlink, stream_upload_to_tmp

router = APIRouter(prefix="/api/v1/uploads", tags=["uploads"])
logger = logging.getLogger(__name__)

MAX_MODEL_BYTES = 500 * 1024 * 1024
MAX_DATASET_BYTES = 2 * 1024 * 1024 * 1024
MULTIPART_OVERHEAD_BYTES = 1024 * 1024


def upload_gate(kind: str):
    async def _gate(
        request: Request,
        user: CurrentUser,
        db: AsyncSession = Depends(get_db),
    ):
        raw_cl = request.headers.get("content-length")
        if raw_cl is None:
            raise ProblemError(411, "length_required", "Content-Length header is required")
        try:
            content_length = int(raw_cl)
        except ValueError as exc:
            raise ProblemError(400, "invalid_content_length", "Invalid Content-Length header") from exc
        if content_length < 0:
            raise ProblemError(400, "invalid_content_length", "Invalid Content-Length header")

        cap = MAX_MODEL_BYTES if kind == "model" else MAX_DATASET_BYTES
        if content_length > cap + MULTIPART_OVERHEAD_BYTES:
            raise ProblemError(
                413,
                "payload_too_large",
                f"Upload exceeds maximum allowed size of {cap} bytes",
            )

        cfg = request.app.state.settings
        inflight: dict[tuple[int, str], int] = request.app.state.upload_inflight
        inflight_lock: asyncio.Lock = request.app.state.upload_inflight_lock
        reserved = False

        if cfg.rate_limit_enabled:
            async with inflight_lock:
                in_flight_count = inflight.get((user.id, kind), 0)
                if in_flight_count >= cfg.quota_unused_uploads:
                    raise rate_limited(
                        "too_many_unused_uploads",
                        "Too many uploads in progress; wait for them to finish",
                        30,
                    )

                rule = f"upload_{kind}"
                dec = check(
                    request,
                    rule,
                    "user",
                    str(user.id),
                    user_key(rule, user.id),
                    cfg.rl_uploads_per_day,
                    86400,
                )
                if not dec.allowed:
                    raise rate_limited(
                        "upload_daily_limit",
                        f"Daily {kind} upload limit reached; try again in {dec.retry_after}s",
                        dec.retry_after,
                    )

                await db.execute(select(User.id).where(User.id == user.id).with_for_update())
                cutoff = datetime.now(UTC) - timedelta(hours=24)
                stored = list(
                    (
                        await db.execute(
                            select(Artifact)
                            .where(
                                Artifact.owner_id == user.id,
                                Artifact.kind == kind,
                                Artifact.created_at > cutoff,
                            )
                            .order_by(Artifact.created_at.asc(), Artifact.id.asc())
                        )
                    )
                    .scalars()
                    .all()
                )
                to_unlink: list[Path] = []
                while stored and len(stored) + in_flight_count >= cfg.quota_unused_uploads:
                    oldest = stored.pop(0)
                    to_unlink.append(Path(oldest.path))
                    await db.delete(oldest)

                if len(stored) + in_flight_count >= cfg.quota_unused_uploads:
                    await db.commit()
                    raise rate_limited(
                        "too_many_unused_uploads",
                        "Too many uploads in progress; wait for them to finish",
                        30,
                    )

                await db.commit()

                if to_unlink:
                    for path in to_unlink:
                        try:
                            path.unlink(missing_ok=True)
                        except OSError as exc:
                            log_event(
                                logger,
                                logging.WARNING,
                                "upload_unlink_failed",
                                f"Failed to delete replaced upload {path.name}: {exc}",
                                kind=kind,
                                file=path.name,
                            )
                        log_event(
                            logger,
                            logging.INFO,
                            "upload_replaced",
                            "Replaced oldest unused upload",
                            kind=kind,
                            user_id=user.id,
                        )

                inflight[(user.id, kind)] = in_flight_count + 1
                reserved = True

        try:
            yield
        finally:
            if reserved:
                async with inflight_lock:
                    cur = inflight.get((user.id, kind), 0)
                    if cur <= 1:
                        inflight.pop((user.id, kind), None)
                    else:
                        inflight[(user.id, kind)] = cur - 1

    return _gate


def _validate_onnx_file(path: Path, filename: str | None) -> None:
    label = filename or path.name
    try:
        onnx.load(str(path), load_external_data=False)
    except Exception as exc:
        raise ProblemError(
            400,
            "model_not_valid_onnx",
            f"The uploaded model file ('{label}') is not a valid ONNX model and could not be loaded: {exc}",
        ) from exc


def _validate_dataset_zip(path: Path) -> None:
    try:
        zf = zipfile.ZipFile(path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise ProblemError(
            400,
            "dataset_not_valid_zip",
            f"The uploaded dataset file is not a valid ZIP archive: {exc}",
        ) from exc

    with zf:
        top_dirs: set[str] = set()
        cal_classes: set[str] = set()
        eval_classes: set[str] = set()
        cal_hashes: dict[str, str] = {}
        cal_count = 0
        eval_entries: list[tuple[str, zipfile.ZipInfo]] = []

        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = [p for p in PurePosixPath(info.filename).parts if p not in ("", ".")]
            if not parts or parts[0] == "__MACOSX" or parts[-1].startswith("._"):
                continue
            top = parts[0]
            top_dirs.add(top)
            if top not in ("calibration", "eval"):
                continue
            if len(parts) < 3:
                continue
            cls_name = parts[1]
            if top == "calibration":
                cal_classes.add(cls_name)
                cal_count += 1
                with zf.open(info, "r") as f:
                    digest = hashlib.sha256(f.read()).hexdigest()
                cal_hashes.setdefault(digest, info.filename)
            else:
                eval_classes.add(cls_name)
                eval_entries.append((info.filename, info))

        if "calibration" not in top_dirs or "eval" not in top_dirs or not cal_classes or not eval_classes:
            found = ", ".join(sorted(top_dirs)) if top_dirs else "none"
            raise ProblemError(
                400,
                "dataset_missing_split",
                f"Dataset ZIP is missing a required split folder: expected calibration/ and eval/ with class subfolders at the top level, found [{found}].",
            )

        if cal_classes != eval_classes:
            cal_str = ",".join(sorted(cal_classes))
            eval_str = ",".join(sorted(eval_classes))
            raise ProblemError(
                400,
                "dataset_class_mismatch",
                f"Dataset class folders do not match between calibration/ and eval/: calibration classes: [{cal_str}]; eval classes: [{eval_str}].",
            )

        if cal_count < 100:
            raise ProblemError(
                400,
                "dataset_calibration_too_small",
                f"Calibration split has too few images in calibration/: expected >= 100 images, got {cal_count}.",
            )

        for rel_path, info in eval_entries:
            with zf.open(info, "r") as f:
                digest = hashlib.sha256(f.read()).hexdigest()
            if digest in cal_hashes:
                raise ProblemError(
                    400,
                    "dataset_splits_overlap",
                    f"Image appears in both calibration/ and eval/: {rel_path}",
                )


@router.post("/model")
async def upload_model(
    request: Request,
    user: CurrentUser,
    _: None = Depends(upload_gate("model")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    form = await request.form()
    file = form.get("file")
    if file is None or not hasattr(file, "read"):
        raise ProblemError(400, "missing_file", "Multipart field 'file' is required")

    artifact_dir = request.app.state.settings.artifact_dir
    tmp_path, size_bytes = await stream_upload_to_tmp(artifact_dir, file, ".onnx", MAX_MODEL_BYTES)

    try:
        await asyncio.to_thread(_validate_onnx_file, tmp_path, file.filename)
    except Exception:
        safe_unlink(tmp_path)
        raise

    upload_id = "u_" + secrets.token_urlsafe(16)
    db.add(
        Artifact(
            upload_id=upload_id,
            owner_id=user.id,
            kind="model",
            path=str(tmp_path),
            original_filename=file.filename,
            size_bytes=size_bytes,
        )
    )
    await db.commit()
    return {"upload_id": upload_id}


@router.post("/dataset")
async def upload_dataset(
    request: Request,
    user: CurrentUser,
    _: None = Depends(upload_gate("dataset")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    form = await request.form()
    file = form.get("file")
    if file is None or not hasattr(file, "read"):
        raise ProblemError(400, "missing_file", "Multipart field 'file' is required")

    artifact_dir = request.app.state.settings.artifact_dir
    tmp_path, size_bytes = await stream_upload_to_tmp(artifact_dir, file, ".zip", MAX_DATASET_BYTES)

    try:
        await asyncio.to_thread(_validate_dataset_zip, tmp_path)
    except Exception:
        safe_unlink(tmp_path)
        raise

    upload_id = "u_" + secrets.token_urlsafe(16)
    db.add(
        Artifact(
            upload_id=upload_id,
            owner_id=user.id,
            kind="dataset",
            path=str(tmp_path),
            original_filename=file.filename,
            size_bytes=size_bytes,
        )
    )
    await db.commit()
    return {"upload_id": upload_id}
