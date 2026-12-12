from collections.abc import Iterable
from dataclasses import dataclass
import io
from pathlib import Path, PurePosixPath
import zipfile

import numpy as np
import onnx
from onnxruntime.quantization import CalibrationDataReader
from PIL import Image

VALID_PREPROCESS_MODES = ("zero_to_one", "imagenet_meanstd", "symmetric")
_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


class DatasetCalibrationError(Exception):
    def __init__(self, image_path: str, reason: str) -> None:
        self.image_path = image_path
        self.reason = reason
        super().__init__(f"Corrupt calibration image '{image_path}': {reason}")


class DatasetEvalError(Exception):
    pass


@dataclass
class PreparedDataset:
    input_name: str
    cal_tensors: list[np.ndarray]
    eval_samples: list[tuple[np.ndarray, int]]
    classes: list[str]
    eval_warnings: list[str]


class ListCalibrationDataReader(CalibrationDataReader):
    def __init__(self, input_name: str, tensors: list[np.ndarray]) -> None:
        self._input_name = input_name
        self._tensors = tensors
        self._idx = 0

    def get_next(self) -> dict[str, np.ndarray] | None:  # pyright: ignore[reportIncompatibleMethodOverride]
        if self._idx >= len(self._tensors):
            return None
        item = {self._input_name: self._tensors[self._idx]}
        self._idx += 1
        return item

    def rewind(self) -> None:
        self._idx = 0


def inspect_model_input(model_path: Path) -> tuple[str, tuple[int, int], int, bool]:
    """Returns (input_name, (height, width), channels, is_nhwc)."""
    model = onnx.load(str(model_path), load_external_data=False)
    inp = model.graph.input[0]
    dims = [d.dim_value for d in inp.type.tensor_type.shape.dim]
    # Default to NCHW (3, 32, 32)
    channels = 3
    height = 32
    width = 32
    is_nhwc = False
    if len(dims) == 4:
        if dims[1] in (1, 3) and (dims[3] not in (1, 3)):
            channels = dims[1] or 3
            height = dims[2] or 32
            width = dims[3] or 32
            is_nhwc = False
        elif dims[3] in (1, 3):
            height = dims[1] or 32
            width = dims[2] or 32
            channels = dims[3] or 3
            is_nhwc = True
        else:
            channels = dims[1] or 3
            height = dims[2] or 32
            width = dims[3] or 32
    return inp.name, (height, width), channels, is_nhwc


def sort_class_names(names: Iterable[str]) -> list[str]:
    """Sort class names numerically when all are non-negative integers, else lexicographically."""
    unique = set(names)
    if unique and all(name.isascii() and name.isdigit() for name in unique):
        return sorted(unique, key=int)
    return sorted(unique)


def _apply_preprocess(arr: np.ndarray, channels: int, preprocess_mode: str) -> np.ndarray:
    if preprocess_mode == "zero_to_one":
        return arr
    if preprocess_mode == "symmetric":
        return arr * np.float32(2.0) - np.float32(1.0)
    if preprocess_mode == "imagenet_meanstd":
        if channels == 3:
            return (arr - _IMAGENET_MEAN) / _IMAGENET_STD
        return (arr - _IMAGENET_MEAN.mean()) / _IMAGENET_STD.mean()
    raise ValueError(f"Unsupported preprocess_mode: {preprocess_mode}")


def _decode_image(
    raw_bytes: bytes,
    size: tuple[int, int],
    channels: int,
    is_nhwc: bool,
    preprocess_mode: str = "zero_to_one",
) -> np.ndarray:
    with Image.open(io.BytesIO(raw_bytes)) as img:
        img.load()
        mode = "L" if channels == 1 else "RGB"
        converted = img.convert(mode)
        resized = converted.resize((size[1], size[0]), Image.Resampling.BILINEAR)
        arr = np.asarray(resized, dtype=np.float32) / 255.0
    if channels == 1 and arr.ndim == 2:
        arr = arr[:, :, np.newaxis]
    arr = _apply_preprocess(arr, channels, preprocess_mode)
    if not is_nhwc:
        arr = np.transpose(arr, (2, 0, 1))
    return np.expand_dims(arr, axis=0).astype(np.float32)


def load_and_validate_dataset(
    dataset_zip: Path,
    model_path: Path,
    preprocess_mode: str = "zero_to_one",
) -> PreparedDataset:
    if preprocess_mode not in VALID_PREPROCESS_MODES:
        raise ValueError(f"Unsupported preprocess_mode: {preprocess_mode}")
    input_name, hw, channels, is_nhwc = inspect_model_input(model_path)

    cal_entries: list[tuple[str, str, zipfile.ZipInfo]] = []
    eval_entries: list[tuple[str, str, zipfile.ZipInfo]] = []

    with zipfile.ZipFile(dataset_zip, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = [p for p in PurePosixPath(info.filename).parts if p not in ("", ".")]
            if not parts or parts[0] == "__MACOSX" or parts[-1].startswith("._"):
                continue
            if len(parts) < 3:
                continue
            split, cls_name = parts[0], parts[1]
            if split == "calibration":
                cal_entries.append((info.filename, cls_name, info))
            elif split == "eval":
                eval_entries.append((info.filename, cls_name, info))

        classes = sort_class_names(
            {cls for _, cls, _ in cal_entries} | {cls for _, cls, _ in eval_entries}
        )
        class_to_idx = {cls: i for i, cls in enumerate(classes)}

        cal_tensors: list[np.ndarray] = []
        for rel_path, _, info in sorted(cal_entries, key=lambda x: x[0]):
            try:
                raw = zf.read(info)
                tensor = _decode_image(raw, hw, channels, is_nhwc, preprocess_mode)
                cal_tensors.append(tensor)
            except Exception as exc:
                raise DatasetCalibrationError(rel_path, str(exc)) from exc

        eval_samples: list[tuple[np.ndarray, int]] = []
        eval_warnings: list[str] = []
        for rel_path, cls_name, info in sorted(eval_entries, key=lambda x: x[0]):
            try:
                raw = zf.read(info)
                tensor = _decode_image(raw, hw, channels, is_nhwc, preprocess_mode)
                eval_samples.append((tensor, class_to_idx[cls_name]))
            except Exception as exc:
                eval_warnings.append(f"Skipped corrupt eval image '{rel_path}': {exc}")

    if not eval_samples:
        raise DatasetEvalError("No valid eval images could be decoded.")

    return PreparedDataset(
        input_name=input_name,
        cal_tensors=cal_tensors,
        eval_samples=eval_samples,
        classes=classes,
        eval_warnings=eval_warnings,
    )
