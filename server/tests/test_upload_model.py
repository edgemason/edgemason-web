from pathlib import Path

from httpx import AsyncClient
import pytest

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


@pytest.mark.asyncio
async def test_upload_valid_onnx_and_corrupt_onnx(client: AsyncClient) -> None:
    onnx_bytes = (FIXTURES_DIR / "toy_cifar.onnx").read_bytes()
    resp = await client.post(
        "/api/v1/uploads/model",
        files={"file": ("toy_cifar.onnx", onnx_bytes, "application/octet-stream")},
        headers={"X-Dev-User": "alice"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["upload_id"].startswith("u_")

    bad_resp = await client.post(
        "/api/v1/uploads/model",
        files={"file": ("broken_model.onnx", b"not-an-onnx-protobuf", "application/octet-stream")},
        headers={"X-Dev-User": "alice"},
    )
    assert bad_resp.status_code == 400
    assert bad_resp.headers["content-type"].startswith("application/problem+json")
    err = bad_resp.json()
    assert err["error"] == "model_not_valid_onnx"
    assert "broken_model.onnx" in err["error_description"]
