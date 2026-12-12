import io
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

    with pytest.raises(ValueError, match="Unsupported preprocess_mode"):
        _decode_image(raw, (4, 4), 3, is_nhwc=False, preprocess_mode="invalid")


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
async def test_jobs_api_preprocess_mode_validation_and_ui(client: AsyncClient) -> None:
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
    assert detail_default.json()["preprocess_mode"] == "zero_to_one"

    # 3. All three valid modes accepted & rendered on /jobs/{id}
    for mode in ("zero_to_one", "imagenet_meanstd", "symmetric"):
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
        detail_html = await client.get(f"/jobs/{jid}")
        assert detail_html.status_code == 200
        assert f"Preprocessing: {mode}" in detail_html.text

    # 4. /jobs/new renders select + §2.3 help text + §3.4 disclosure text
    new_html = await client.get("/jobs/new")
    assert new_html.status_code == 200
    assert 'name="preprocess_mode"' in new_html.text
    assert 'value="zero_to_one"' in new_html.text
    assert 'value="imagenet_meanstd"' in new_html.text
    assert 'value="symmetric"' in new_html.text
    assert "Check your model's source page" in new_html.text
    assert "Class folder names must sort (numerically if all-numeric, else alphabetically)" in new_html.text
