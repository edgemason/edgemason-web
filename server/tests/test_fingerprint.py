import copy
import json

from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.models import Device, Report
from tests.conftest import pair_device


@pytest.mark.asyncio
async def test_fingerprint_set_and_serial_stripped(
    client: AsyncClient,
    app_instance,
    fixture_report: dict,
) -> None:
    device_id, token = await pair_device(client, "alice")

    report_with_serial = copy.deepcopy(fixture_report)
    report_with_serial["cpu"]["serial"] = "10000000abcdef12"

    resp = await client.post(
        f"/api/v1/devices/{device_id}/reports",
        json=report_with_serial,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202
    assert resp.json() == {"stored": True}

    async with app_instance.state.session_maker() as session:
        dev = (await session.execute(select(Device).where(Device.id == device_id))).scalar_one()
        assert dev.fingerprint is not None
        assert len(dev.fingerprint) == 32

        rep = (await session.execute(select(Report).where(Report.device_id == device_id))).scalar_one()
        assert "serial" not in rep.body["cpu"]
        assert "10000000abcdef12" not in json.dumps(rep.body)

    detail = await client.get(
        f"/api/v1/devices/{device_id}",
        headers={"X-Dev-User": "alice"},
    )
    assert detail.status_code == 200
    assert "10000000abcdef12" not in detail.text
    assert "serial" not in detail.json()["cpu"]

    # Subsequent upload with matching serial succeeds
    resp2 = await client.post(
        f"/api/v1/devices/{device_id}/reports",
        json=report_with_serial,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp2.status_code == 202
