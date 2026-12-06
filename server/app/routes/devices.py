from fastapi import APIRouter, Depends, Request
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.errors import ProblemError
from app.models import Device, Report, User
from app.routes.pairing import require_dev_user

router = APIRouter(prefix="/api/v1", tags=["devices"])


async def _get_user_by_handle(db: AsyncSession, handle: str) -> User | None:
    stmt = select(User).where(User.handle == handle)
    return (await db.execute(stmt)).scalar_one_or_none()


@router.get("/devices")
async def list_devices(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    handle = require_dev_user(request)
    user = await _get_user_by_handle(db, handle)
    if user is None:
        return {"devices": []}

    devices_stmt = (
        select(Device)
        .where(Device.owner_id == user.id)
        .order_by(Device.id.asc())
    )
    devices = (await db.execute(devices_stmt)).scalars().all()

    items = []
    for dev in devices:
        report_stmt = (
            select(Report)
            .where(Report.device_id == dev.id)
            .order_by(desc(Report.created_at), desc(Report.id))
            .limit(1)
        )
        latest = (await db.execute(report_stmt)).scalar_one_or_none()
        status = "pending"
        findings = []
        if latest is not None and isinstance(latest.body, dict):
            verdict = latest.body.get("verdict", {})
            status = verdict.get("status", "pending")
            findings = [
                {"code": f.get("code"), "level": f.get("level")}
                for f in verdict.get("findings", [])
            ]
        items.append(
            {
                "id": dev.id,
                "name": dev.name,
                "status": status,
                "last_seen_at": dev.last_seen_at.isoformat() if dev.last_seen_at else None,
                "findings": findings,
            }
        )

    return {"devices": items}


@router.get("/devices/{device_id}")
async def get_device_detail(
    device_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    handle = require_dev_user(request)
    user = await _get_user_by_handle(db, handle)
    if user is None:
        raise ProblemError(404, "device_not_found", "Device not found")

    dev_stmt = select(Device).where(Device.id == device_id, Device.owner_id == user.id)
    dev = (await db.execute(dev_stmt)).scalar_one_or_none()
    if dev is None:
        raise ProblemError(404, "device_not_found", "Device not found")

    report_stmt = (
        select(Report)
        .where(Report.device_id == dev.id)
        .order_by(desc(Report.created_at), desc(Report.id))
        .limit(1)
    )
    latest = (await db.execute(report_stmt)).scalar_one_or_none()
    if latest is None:
        raise ProblemError(404, "report_not_found", "No report uploaded for this device yet")

    return latest.body
