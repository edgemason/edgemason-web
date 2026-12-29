"""Checks of the chosen files, with the messages the old upload form gave (spec F10)."""

import hashlib
from pathlib import Path, PurePosixPath
import zipfile

import onnx

from edgemason_pipeline.dataset import sort_class_names


class CheckError(Exception):
    pass


def check_files(model: Path, dataset: Path) -> None:
    _validate_onnx_file(model)
    _validate_dataset_zip(dataset)


def _validate_onnx_file(path: Path) -> None:
    try:
        onnx.load(str(path), load_external_data=False)
    except Exception as exc:
        raise CheckError(
            f"The uploaded model file ('{path.name}') is not a valid ONNX model and could not be loaded: {exc}"
        ) from exc


def _a_few_folders(names: set[str]) -> str:
    """The first five folder names: a dataset can have thousands."""
    more = ", ..." if len(names) > 5 else ""
    return ", ".join(sort_class_names(names)[:5]) + more


def _missing_classes(split: str, missing: set[str]) -> str:
    text = f"{len(missing)} missing from {split}/"
    return f"{text} ({_a_few_folders(missing)})" if missing else text


def _validate_dataset_zip(path: Path) -> None:
    try:
        zf = zipfile.ZipFile(path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise CheckError(
            f"The uploaded dataset file is not a valid ZIP archive: {exc}"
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
            found = _a_few_folders(top_dirs) if top_dirs else "none"
            raise CheckError(
                f"Dataset ZIP is missing a required split folder: expected calibration/ and eval/ with class subfolders at the top level, found [{found}]."
            )

        if cal_classes != eval_classes:
            raise CheckError(
                "Dataset class folders do not match between calibration/ and eval/: "
                f"{_missing_classes('calibration', eval_classes - cal_classes)}; "
                f"{_missing_classes('eval', cal_classes - eval_classes)}."
            )

        if cal_count < 100:
            raise CheckError(
                f"Calibration split has too few images in calibration/: expected >= 100 images, got {cal_count}."
            )

        for rel_path, info in eval_entries:
            with zf.open(info, "r") as f:
                digest = hashlib.sha256(f.read()).hexdigest()
            if digest in cal_hashes:
                raise CheckError(
                    f"Image appears in both calibration/ and eval/: {rel_path}"
                )
