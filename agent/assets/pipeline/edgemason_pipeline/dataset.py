from collections import deque
from collections.abc import Iterable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
import io
from pathlib import Path, PurePosixPath
import zipfile

import numpy as np
import onnx
from onnxruntime.quantization import CalibrationDataReader
from PIL import Image

VALID_PREPROCESS_MODES = ("zero_to_one", "imagenet_meanstd", "symmetric", "caffe", "raw_0_255")  # supported image normalization modes
# Modes for ImageNet-pretrained checkpoints, which are evaluated with resize + center crop.
_CENTER_CROP_MODES = frozenset({"imagenet_meanstd", "symmetric", "caffe", "raw_0_255"})
# Keras/Caffe "caffe" mode: BGR channel order, per-channel mean subtraction on the 0-255 scale.
_CAFFE_MEAN_BGR = np.array([103.939, 116.779, 123.68], dtype=np.float32)
_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


class DatasetCalibrationError(Exception):
    def __init__(self, image_path: str, reason: str) -> None:
        self.image_path = image_path
        self.reason = reason
        super().__init__(f"Corrupt calibration image '{image_path}': {reason}")


class DatasetEvalError(Exception):
    pass


_BATCH_SIZE = 8  # decoded images held at once while reading through a dataset
_DECODE_THREADS = 2


class DatasetReadError(OSError):
    """An image that was fine when the dataset was checked could not be read again."""


class DatasetChangedError(DatasetReadError):
    pass


@dataclass(frozen=True)
class DecodeSettings:
    size: tuple[int, int]
    channels: int
    is_nhwc: bool
    preprocess_mode: str

    def decode(self, raw_bytes: bytes) -> np.ndarray:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.load()
            mode = "L" if self.channels == 1 else "RGB"
            converted = img.convert(mode)
            if self.preprocess_mode in _CENTER_CROP_MODES:
                resized = _resize_center_crop(converted, self.size)
            else:
                resized = converted.resize((self.size[1], self.size[0]), Image.Resampling.BILINEAR)
            arr = np.asarray(resized, dtype=np.float32) / 255.0
        if self.channels == 1 and arr.ndim == 2:
            arr = arr[:, :, np.newaxis]
        arr = _apply_preprocess(arr, self.channels, self.preprocess_mode)
        if not self.is_nhwc:
            arr = np.transpose(arr, (2, 0, 1))
        return np.expand_dims(arr, axis=0).astype(np.float32)


def _stamp(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


@dataclass(frozen=True, eq=False)
class ZipImages(Sequence):
    """Images of the dataset ZIP, decoded each time they are read and never kept.

    Holds only where they are, so it is cheap to send to a scan worker.
    """

    dataset_zip: Path
    stamp: tuple[int, int]
    settings: DecodeSettings
    entries: list[zipfile.ZipInfo]

    def __len__(self) -> int:
        return len(self.entries)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return self._slice(index)
        entry = self.entries[index]
        with self._open() as zf, self._reading():
            tensor = self.settings.decode(zf.read(entry))
        return self._item(index, tensor)

    def __iter__(self) -> Iterator:
        # A small batch is decoded ahead, beside the model that is running on the one before.
        with self._open() as zf, ThreadPoolExecutor(_DECODE_THREADS) as pool:
            ahead: deque = deque()
            for index, entry in enumerate(self.entries):
                with self._reading():
                    raw_bytes = zf.read(entry)
                ahead.append((index, pool.submit(self.settings.decode, raw_bytes)))
                if len(ahead) == _BATCH_SIZE:
                    yield self._decoded(*ahead.popleft())
            while ahead:
                yield self._decoded(*ahead.popleft())

    def check_unchanged(self) -> None:
        """The ZIP is the user's own file and is read for the whole run."""
        try:
            unchanged = _stamp(self.dataset_zip) == self.stamp
        except OSError:
            unchanged = False
        if not unchanged:
            raise DatasetChangedError(
                f"The dataset file '{self.dataset_zip.name}' changed while it was being used. Start the test again."
            )

    def _open(self) -> zipfile.ZipFile:
        self.check_unchanged()
        with self._reading():
            return zipfile.ZipFile(self.dataset_zip, "r")

    @contextmanager
    def _reading(self) -> Iterator[None]:
        """Every image decoded when the dataset was checked, so a failure now is the computer's."""
        try:
            yield
        except MemoryError:
            raise
        except Exception as exc:
            self.check_unchanged()
            raise DatasetReadError(
                f"Could not read the dataset file '{self.dataset_zip.name}': {exc}. Start the test again."
            ) from exc

    def _decoded(self, index: int, decoded: Future):
        with self._reading():
            tensor = decoded.result()
        return self._item(index, tensor)

    def _item(self, index: int, tensor: np.ndarray):
        return tensor

    def _slice(self, part: slice):
        return replace(self, entries=self.entries[part])


@dataclass(frozen=True, eq=False)
class ZipSamples(ZipImages):
    """Images with their class: items are (tensor, label) pairs."""

    labels: list[int]

    def _item(self, index: int, tensor: np.ndarray):
        return tensor, self.labels[index]

    def _slice(self, part: slice):
        return replace(self, entries=self.entries[part], labels=self.labels[part])


@dataclass
class PreparedDataset:
    input_name: str
    cal_tensors: ZipImages
    eval_samples: ZipSamples
    classes: list[str]
    eval_warnings: list[str]


class TensorCalibrationDataReader(CalibrationDataReader):
    def __init__(self, input_name: str, tensors: Iterable[np.ndarray]) -> None:
        self._input_name = input_name
        self._tensors = tensors
        self.rewind()

    def get_next(self) -> dict[str, np.ndarray] | None:  # pyright: ignore[reportIncompatibleMethodOverride]
        tensor = next(self._remaining, None)
        return None if tensor is None else {self._input_name: tensor}

    def rewind(self) -> None:
        self._remaining = iter(self._tensors)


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
    if preprocess_mode == "raw_0_255":
        return arr * np.float32(255.0)
    if preprocess_mode == "caffe":
        scaled = arr * np.float32(255.0)
        if channels == 3:
            return scaled[..., ::-1] - _CAFFE_MEAN_BGR
        return scaled - _CAFFE_MEAN_BGR.mean()
    raise ValueError(f"Unsupported preprocess_mode: {preprocess_mode}")


_CENTER_CROP_RATIO = 0.875  # standard ImageNet eval: resize to 256, center-crop 224


def _resize_center_crop(img: Image.Image, size: tuple[int, int]) -> Image.Image:
    height, width = size
    scale = max(height / img.height, width / img.width) / _CENTER_CROP_RATIO
    new_w = max(width, round(img.width * scale))
    new_h = max(height, round(img.height * scale))
    resized = img.resize((new_w, new_h), Image.Resampling.BILINEAR)
    left = round((new_w - width) / 2)
    top = round((new_h - height) / 2)
    return resized.crop((left, top, left + width, top + height))


def load_and_validate_dataset(
    dataset_zip: Path,
    model_path: Path,
    preprocess_mode: str,
) -> PreparedDataset:
    if preprocess_mode not in VALID_PREPROCESS_MODES:
        raise ValueError(f"Unsupported preprocess_mode: {preprocess_mode}")
    input_name, hw, channels, is_nhwc = inspect_model_input(model_path)

    cal_entries: list[tuple[str, str, zipfile.ZipInfo]] = []
    eval_entries: list[tuple[str, str, zipfile.ZipInfo]] = []

    stamp = _stamp(dataset_zip)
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

        settings = DecodeSettings(hw, channels, is_nhwc, preprocess_mode)

        # Every image is decoded once here to find the bad ones, and dropped again.
        calibration: list[zipfile.ZipInfo] = []
        for rel_path, _, info in sorted(cal_entries, key=lambda x: x[0]):
            try:
                settings.decode(zf.read(info))
            except MemoryError:
                raise
            except Exception as exc:
                raise DatasetCalibrationError(rel_path, str(exc)) from exc
            calibration.append(info)

        evaluation: list[zipfile.ZipInfo] = []
        labels: list[int] = []
        eval_warnings: list[str] = []
        for rel_path, cls_name, info in sorted(eval_entries, key=lambda x: x[0]):
            try:
                settings.decode(zf.read(info))
            except MemoryError:
                raise
            except Exception as exc:
                eval_warnings.append(f"Skipped corrupt eval image '{rel_path}': {exc}")
                continue
            evaluation.append(info)
            labels.append(class_to_idx[cls_name])

    if not evaluation:
        raise DatasetEvalError("No valid eval images could be decoded.")

    return PreparedDataset(
        input_name=input_name,
        cal_tensors=ZipImages(dataset_zip, stamp, settings, calibration),
        eval_samples=ZipSamples(dataset_zip, stamp, settings, evaluation, labels),
        classes=classes,
        eval_warnings=eval_warnings,
    )
