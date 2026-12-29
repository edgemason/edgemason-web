"""Spec P10 §5.7: the server no longer takes uploads or makes the test images."""

from httpx import AsyncClient
import pytest

from tests.conftest import both_backends
from tests.job_seed import auth, seed_job


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["model", "dataset"])
async def test_the_upload_routes_are_gone(client: AsyncClient, kind: str) -> None:
    resp = await client.post(f"/api/v1/uploads/{kind}", files={"file": ("f", b"x")})

    assert resp.status_code == 404


@both_backends
@pytest.mark.asyncio
async def test_missing_test_images_are_a_404_for_the_pi(client: AsyncClient, app_instance) -> None:
    _, pi_token, job_id, _ = await seed_job(client, app_instance, ["waiting"])
    storage = app_instance.state.storage
    await storage.delete([k for k in await storage.list_keys() if k.endswith("inputs.npy")])
    job_dir = app_instance.state.settings.artifact_dir / str(job_id)
    (job_dir / "_samples_cache").mkdir(parents=True)  # left by the old server-side scan
    (job_dir / "_samples_cache" / "eval_tensors.npy").write_bytes(b"not an array")

    resp = await client.get(f"/api/v1/jobs/{job_id}/inputs", headers=auth(pi_token))

    assert resp.status_code == 404
    assert resp.json()["error"] == "inputs_not_found"
