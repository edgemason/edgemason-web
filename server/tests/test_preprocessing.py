import io
from dataclasses import replace
from pathlib import Path
import zipfile

from httpx import AsyncClient
import numpy as np
from PIL import Image
import pytest

from app.optimizer.dataset import (
    _decode_image,
    load_and_validate_dataset,
    sort_class_names,
)
from tests.conftest import pair_device

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def _solid_png_bytes(rgb: tuple[int, int, int], size: tuple[int, int] = (4, 4)) -> bytes:
    img = Image.new("RGB", size, rgb)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_decode_image_preprocess_modes() -> None:
    # Exact /255 values: 102/255 = 0.4, 153/255 = 0.6, 204/255 = 0.8
    raw = _solid_png_bytes((102, 153, 204), size=(4, 4))

    arr_z2o = _decode_image(raw, (4, 4), 3, is_nhwc=False, preprocess_mode="zero_to_one")
    assert arr_z2o.shape == (1, 3, 4, 4)
    np.testing.assert_allclose(arr_z2o[0, 0], 0.4, atol=1e-5)
    np.testing.assert_allclose(arr_z2o[0, 1], 0.6, atol=1e-5)
    np.testing.assert_allclose(arr_z2o[0, 2], 0.8, atol=1e-5)

    arr_sym = _decode_image(raw, (4, 4), 3, is_nhwc=False, preprocess_mode="symmetric")
    assert arr_sym.shape == (1, 3, 4, 4)
    np.testing.assert_allclose(arr_sym[0, 0], 102 / 127.5 - 1.0, atol=1e-5)
    np.testing.assert_allclose(arr_sym[0, 1], 153 / 127.5 - 1.0, atol=1e-5)
    np.testing.assert_allclose(arr_sym[0, 2], 204 / 127.5 - 1.0, atol=1e-5)

    arr_img = _decode_image(raw, (4, 4), 3, is_nhwc=False, preprocess_mode="imagenet_meanstd")
    assert arr_img.shape == (1, 3, 4, 4)
    np.testing.assert_allclose(arr_img[0, 0], (0.4 - 0.485) / 0.229, atol=1e-5)
    np.testing.assert_allclose(arr_img[0, 1], (0.6 - 0.456) / 0.224, atol=1e-5)
    np.testing.assert_allclose(arr_img[0, 2], (0.8 - 0.406) / 0.225, atol=1e-5)

    arr_raw = _decode_image(raw, (4, 4), 3, is_nhwc=False, preprocess_mode="raw_0_255")
    np.testing.assert_allclose(arr_raw[0, 0], 102.0, atol=1e-3)
    np.testing.assert_allclose(arr_raw[0, 1], 153.0, atol=1e-3)
    np.testing.assert_allclose(arr_raw[0, 2], 204.0, atol=1e-3)

    # caffe: channels reordered to BGR, then per-channel mean subtracted on the 0-255 scale
    arr_caffe = _decode_image(raw, (4, 4), 3, is_nhwc=False, preprocess_mode="caffe")
    np.testing.assert_allclose(arr_caffe[0, 0], 204.0 - 103.939, atol=1e-3)
    np.testing.assert_allclose(arr_caffe[0, 1], 153.0 - 116.779, atol=1e-3)
    np.testing.assert_allclose(arr_caffe[0, 2], 102.0 - 123.68, atol=1e-3)

    arr_caffe_nhwc = _decode_image(raw, (4, 4), 3, is_nhwc=True, preprocess_mode="caffe")
    np.testing.assert_allclose(arr_caffe_nhwc[0, :, :, 0], 204.0 - 103.939, atol=1e-3)

    with pytest.raises(ValueError, match="Unsupported preprocess_mode"):
        _decode_image(raw, (4, 4), 3, is_nhwc=False, preprocess_mode="invalid")


def test_imagenet_meanstd_center_crops_instead_of_stretching() -> None:
    # 32x16 image: red centre column band, blue edges. Center crop keeps only red; stretching keeps blue.
    img = Image.new("RGB", (32, 16), (0, 0, 255))
    img.paste((255, 0, 0), (6, 0, 26, 16))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw = buf.getvalue()

    cropped = _decode_image(raw, (8, 8), 3, is_nhwc=False, preprocess_mode="imagenet_meanstd")
    assert cropped.shape == (1, 3, 8, 8)
    np.testing.assert_allclose(cropped[0, 0], (1.0 - 0.485) / 0.229, atol=1e-5)
    np.testing.assert_allclose(cropped[0, 2], (0.0 - 0.406) / 0.225, atol=1e-5)

    stretched = _decode_image(raw, (8, 8), 3, is_nhwc=False, preprocess_mode="zero_to_one")
    assert stretched[0, 2, :, 0].mean() > 0.5

    # Every pretrained-checkpoint mode crops; only zero_to_one keeps the plain stretch.
    for mode in ("symmetric", "caffe", "raw_0_255"):
        arr = _decode_image(raw, (8, 8), 3, is_nhwc=False, preprocess_mode=mode)
        blue_idx = 0 if mode == "caffe" else 2
        red_idx = 2 if mode == "caffe" else 0
        assert arr[0, red_idx].min() > arr[0, blue_idx].max(), mode


def test_measure_top1_top5(tmp_path: Path) -> None:
    import onnx
    from onnx import TensorProto, helper

    from app.optimizer.evaluate import measure_top1_top5

    graph = helper.make_graph(
        [helper.make_node("Identity", ["x"], ["y"])],
        "id",
        [helper.make_tensor_value_info("x", TensorProto.FLOAT, [1, 10])],
        [helper.make_tensor_value_info("y", TensorProto.FLOAT, [1, 10])],
    )
    model_path = tmp_path / "id.onnx"
    onnx.save(helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)]), model_path)

    scores = np.arange(10, dtype=np.float32)[None]  # class 9 highest, classes 5..9 are top-5
    samples = [(scores, 9), (scores, 6), (scores, 0)]
    top1, top5 = measure_top1_top5(model_path, samples, "x")
    assert top1 == pytest.approx(1 / 3)
    assert top5 == pytest.approx(2 / 3)


def test_sort_class_names_numeric_and_lexicographic() -> None:
    numeric = [str(i) for i in reversed(range(1000))]
    assert sort_class_names(numeric) == [str(i) for i in range(1000)]

    assert sort_class_names(["dogs", "cats"]) == ["cats", "dogs"]
    assert sort_class_names(["10", "2", "cats"]) == ["10", "2", "cats"]


def test_load_and_validate_dataset_numeric_sort_and_preprocess(tmp_path: Path) -> None:
    zip_path = tmp_path / "numeric.zip"
    # Distinct solid colors per class so we can verify both label index and normalization
    class_colors = {
        "10": (255, 0, 0),
        "2": (0, 255, 0),
        "0": (0, 0, 255),
    }
    with zipfile.ZipFile(zip_path, "w") as zf:
        for cls_name, rgb in class_colors.items():
            zf.writestr(f"calibration/{cls_name}/c.png", _solid_png_bytes(rgb, size=(32, 32)))
            zf.writestr(f"eval/{cls_name}/e.png", _solid_png_bytes(rgb, size=(32, 32)))

    prepared = load_and_validate_dataset(
        zip_path,
        FIXTURES_DIR / "toy_cifar.onnx",
        preprocess_mode="symmetric",
    )
    assert prepared.classes == ["0", "2", "10"]

    # eval_entries are iterated sorted by zip path: eval/0/e.png, eval/10/e.png, eval/2/e.png
    labels = [label for _, label in prepared.eval_samples]
    assert labels == [0, 2, 1]

    # Verify symmetric normalization was applied to eval tensors (class "0" is blue=(0,0,255) -> [-1, -1, 1])
    tensor_cls_0 = prepared.eval_samples[0][0]
    np.testing.assert_allclose(tensor_cls_0[0, 0], -1.0, atol=1e-5)
    np.testing.assert_allclose(tensor_cls_0[0, 1], -1.0, atol=1e-5)
    np.testing.assert_allclose(tensor_cls_0[0, 2], 1.0, atol=1e-5)


@pytest.mark.asyncio
async def test_jobs_api_preprocess_mode_validation_and_ui(
    app_instance, client: AsyncClient
) -> None:
    app_instance.state.settings = replace(
        app_instance.state.settings,
        quota_active_jobs=10,
    )
    device_id, _ = await pair_device(client, "alice")

    async def _upload_pair() -> tuple[str, str]:
        m_resp = await client.post(
            "/api/v1/uploads/model",
            files={"file": ("toy_cifar.onnx", (FIXTURES_DIR / "toy_cifar.onnx").read_bytes(), "application/octet-stream")},
        )
        assert m_resp.status_code == 200
        d_resp = await client.post(
            "/api/v1/uploads/dataset",
            files={"file": ("toy_dataset.zip", (FIXTURES_DIR / "toy_dataset.zip").read_bytes(), "application/zip")},
        )
        assert d_resp.status_code == 200
        return m_resp.json()["upload_id"], d_resp.json()["upload_id"]

    # 1. Invalid preprocess_mode -> 400 + ProblemError
    m_id, d_id = await _upload_pair()
    bad_resp = await client.post(
        "/api/v1/jobs",
        json={
            "device_id": device_id,
            "model_upload_id": m_id,
            "dataset_upload_id": d_id,
            "limit_latency_ms": 20,
            "limit_memory_mb": 500,
            "limit_accuracy_drop": 0.05,
            "preprocess_mode": "not_a_mode",
        },
    )
    assert bad_resp.status_code == 400
    assert bad_resp.headers["content-type"].startswith("application/problem+json")
    assert bad_resp.json()["error"] == "invalid_preprocess_mode"

    # 2. Omitted preprocess_mode -> defaults to zero_to_one
    default_resp = await client.post(
        "/api/v1/jobs",
        json={
            "device_id": device_id,
            "model_upload_id": m_id,
            "dataset_upload_id": d_id,
            "limit_latency_ms": 20,
            "limit_memory_mb": 500,
            "limit_accuracy_drop": 0.05,
        },
    )
    assert default_resp.status_code == 201
    default_job_id = default_resp.json()["job_id"]
    detail_default = await client.get(f"/api/v1/jobs/{default_job_id}")
    assert detail_default.status_code == 200
    assert detail_default.json()["preprocess_mode"] == "imagenet_meanstd"

    # 3. All valid modes accepted & rendered on /jobs/{id}
    for mode in ("zero_to_one", "imagenet_meanstd", "symmetric", "caffe", "raw_0_255"):
        m_id, d_id = await _upload_pair()
        resp = await client.post(
            "/api/v1/jobs",
            json={
                "device_id": device_id,
                "model_upload_id": m_id,
                "dataset_upload_id": d_id,
                "limit_latency_ms": 20,
                "limit_memory_mb": 500,
                "limit_accuracy_drop": 0.05,
                "preprocess_mode": mode,
            },
        )
        assert resp.status_code == 201
        jid = resp.json()["job_id"]
        detail_json = await client.get(f"/api/v1/jobs/{jid}")
        assert detail_json.status_code == 200
        assert detail_json.json()["preprocess_mode"] == mode
