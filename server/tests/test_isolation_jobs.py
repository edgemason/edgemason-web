from httpx import AsyncClient
import pytest

from tests.conftest import set_auth_user
from tests.job_seed import seed_job


@pytest.mark.asyncio
async def test_cross_user_job_isolation_returns_404(client: AsyncClient, app_instance) -> None:
    _, _, job_id, (cand_id,) = await seed_job(client, app_instance, ["completed"], user="bob")

    set_auth_user(app_instance, "alice")
    assert (await client.get(f"/api/v1/jobs/{job_id}")).status_code == 404
    assert (await client.post(f"/api/v1/jobs/{job_id}/cancel")).status_code == 404
    assert (await client.get(f"/api/v1/jobs/{job_id}/candidates/{cand_id}/download")).status_code == 404
