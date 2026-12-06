import copy

from httpx import AsyncClient
import pytest
from sqlalchemy import func, select

from app.models import Report
from tests.conftest import pair_device


@pytest.mark.asyncio
async def test_upload_missing_cpu_features_rejected(
    client: AsyncClient,
    app_instance,
    fixture_report: dict,
) -> None:
    device_id, token = await pair_device(client, "alice")

    bad_report = copy.deepcopy(fixture_report)
    del bad_report["cpu"]["features"]

    resp = await client.post(
        f"/api/v1/devices/{device_id}/reports",
        json=bad_report,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "schema_invalid"

    async with app_instance.state.session_maker() as session:
        count = (await session.execute(select(func.count()).select_from(Report))).scalar_one()
        assert count == 0
