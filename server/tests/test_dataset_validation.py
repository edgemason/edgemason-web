import io
import zipfile

from httpx import AsyncClient
import pytest


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_dataset_not_valid_zip(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/uploads/dataset",
        files={"file": ("bad.zip", b"not-a-zip", "application/zip")},
        headers={"X-Dev-User": "alice"},
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "dataset_not_valid_zip"


@pytest.mark.asyncio
async def test_dataset_missing_split(client: AsyncClient) -> None:
    payload = _zip_bytes({"calibration/cats/0.png": b"img"})
    resp = await client.post(
        "/api/v1/uploads/dataset",
        files={"file": ("ds.zip", payload, "application/zip")},
        headers={"X-Dev-User": "alice"},
    )
    assert resp.status_code == 400
    err = resp.json()
    assert err["error"] == "dataset_missing_split"
    assert "calibration/" in err["error_description"]
    assert "eval/" in err["error_description"]


@pytest.mark.asyncio
async def test_dataset_class_mismatch(client: AsyncClient) -> None:
    entries = {f"calibration/cats/{i}.png": f"c{i}".encode() for i in range(100)}
    entries["eval/cats/e0.png"] = b"ec0"
    entries["eval/dogs/e1.png"] = b"ed1"
    resp = await client.post(
        "/api/v1/uploads/dataset",
        files={"file": ("ds.zip", _zip_bytes(entries), "application/zip")},
        headers={"X-Dev-User": "alice"},
    )
    assert resp.status_code == 400
    err = resp.json()
    assert err["error"] == "dataset_class_mismatch"
    assert "cats" in err["error_description"]
    assert "dogs" in err["error_description"]


@pytest.mark.asyncio
async def test_dataset_calibration_too_small(client: AsyncClient) -> None:
    entries = {f"calibration/cats/{i}.png": f"c{i}".encode() for i in range(25)}
    entries["eval/cats/e0.png"] = b"ec0"
    resp = await client.post(
        "/api/v1/uploads/dataset",
        files={"file": ("ds.zip", _zip_bytes(entries), "application/zip")},
        headers={"X-Dev-User": "alice"},
    )
    assert resp.status_code == 400
    err = resp.json()
    assert err["error"] == "dataset_calibration_too_small"
    assert "calibration/" in err["error_description"]
    assert "25" in err["error_description"]


@pytest.mark.asyncio
async def test_dataset_splits_overlap(client: AsyncClient) -> None:
    entries = {f"calibration/cats/{i}.png": f"cal_{i}".encode() for i in range(100)}
    entries["eval/cats/dup.png"] = b"cal_0"
    resp = await client.post(
        "/api/v1/uploads/dataset",
        files={"file": ("ds.zip", _zip_bytes(entries), "application/zip")},
        headers={"X-Dev-User": "alice"},
    )
    assert resp.status_code == 400
    err = resp.json()
    assert err["error"] == "dataset_splits_overlap"
    assert "eval/cats/dup.png" in err["error_description"]
