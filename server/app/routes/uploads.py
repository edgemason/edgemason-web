import asyncio
import hashlib
from pathlib import Path, PurePosixPath
import secrets
import zipfile

from fastapi import APIRouter, Depends, File, Request, UploadFile
import onnx
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.errors import ProblemError
from app.models import Artifact, User
from app.routes.pairing import require_dev_user
from app.storage import safe_unlink, stream_upload_to_tmp

router = APIRouter(prefix="/api/v1/uploads", tags=["uploads"])

MAX_MODEL_BYTES = 500 * 1024 * 1024
MAX_DATASET_BYTES = 2 * 1024 * 1024 * 1024


async def _upsert_dev_user(db: AsyncSession, handle: str) -> int:
    stmt = (
        pg_insert(User)
        .values(handle=handle)
        .on_conflict_do_update(index_elements=[User.handle], set_={"handle": handle})
        .returning(User.id)
    )
    return (await db.execute(stmt)).scalar_one()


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
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
) -> dict:
    handle = require_dev_user(request)
    artifact_dir = request.app.state.settings.artifact_dir
    tmp_path, size_bytes = await stream_upload_to_tmp(artifact_dir, file, ".onnx", MAX_MODEL_BYTES)

    try:
        await asyncio.to_thread(_validate_onnx_file, tmp_path, file.filename)
    except Exception:
        safe_unlink(tmp_path)
        raise

    owner_id = await _upsert_dev_user(db, handle)
    upload_id = "u_" + secrets.token_urlsafe(16)
    db.add(
        Artifact(
            upload_id=upload_id,
            owner_id=owner_id,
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
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
) -> dict:
    handle = require_dev_user(request)
    artifact_dir = request.app.state.settings.artifact_dir
    tmp_path, size_bytes = await stream_upload_to_tmp(artifact_dir, file, ".zip", MAX_DATASET_BYTES)

    try:
        await asyncio.to_thread(_validate_dataset_zip, tmp_path)
    except Exception:
        safe_unlink(tmp_path)
        raise

    owner_id = await _upsert_dev_user(db, handle)
    upload_id = "u_" + secrets.token_urlsafe(16)
    db.add(
        Artifact(
            upload_id=upload_id,
            owner_id=owner_id,
            kind="dataset",
            path=str(tmp_path),
            original_filename=file.filename,
            size_bytes=size_bytes,
        )
    )
    await db.commit()
    return {"upload_id": upload_id}
