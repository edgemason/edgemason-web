from datetime import UTC, datetime
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from jsonschema import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.errors import ProblemError
from app.models import Device, Report, User
from app.security import compute_fingerprint, hash_device_token

router = APIRouter(prefix="/api/v1", tags=["reports"])


def _extract_bearer_token(request: Request) -> str:
    auth = request.headers.get("Authorization", "")
    scheme, _, token = auth.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ProblemError(401, "invalid_token", "Missing or malformed bearer token")
    return token.strip()


@router.post("/devices/{device_id}/reports", status_code=202)
async def upload_report(
    device_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    max_report_bytes = request.app.state.settings.max_report_bytes
    content_length = request.headers.get("Content-Length")
    if content_length is not None:
        try:
            if int(content_length) > max_report_bytes:
                raise ProblemError(413, "payload_too_large", f"Report exceeds {max_report_bytes} bytes")
        except ValueError:
            pass

    raw_token = _extract_bearer_token(request)
    token_hash = hash_device_token(raw_token)

    raw_body = await request.body()
    if len(raw_body) > max_report_bytes:
        raise ProblemError(413, "payload_too_large", f"Report exceeds {max_report_bytes} bytes")

    stmt = (
        select(Device, User)
        .join(User, User.id == Device.owner_id)
        .where(
            Device.id == device_id,
            Device.device_token_hash == token_hash,
            Device.revoked_at.is_(None),
        )
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        raise ProblemError(401, "invalid_token", "Invalid device token")
    device, owner = row

    try:
        payload = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ProblemError(400, "schema_invalid", f"Invalid JSON: {exc}") from exc

    if not isinstance(payload, dict):
        raise ProblemError(400, "schema_invalid", "Report body must be a JSON object")

    # Strip cpu.serial before schema validation and storage so raw serial never persists.
    serial: str | None = None
    cpu_obj = payload.get("cpu")
    if isinstance(cpu_obj, dict) and "serial" in cpu_obj:
        raw_serial = cpu_obj.pop("serial")
        if raw_serial is not None:
            serial = str(raw_serial)

    validator = request.app.state.report_validator
    try:
        validator.validate(payload)
    except ValidationError as exc:
        raise ProblemError(400, "schema_invalid", exc.message) from exc

    model = payload.get("device", {}).get("model")
    fingerprint = compute_fingerprint(owner.account_salt, serial, model)
    if device.fingerprint is None:
        device.fingerprint = fingerprint
    elif device.fingerprint != fingerprint:
        raise ProblemError(401, "fingerprint_mismatch", "Device fingerprint mismatch")

    hostname = payload.get("device", {}).get("hostname")
    if hostname and device.name == "pending-device":
        device.name = hostname

    collected_at_raw = payload["collected_at"].replace("Z", "+00:00")
    collected_at = datetime.fromisoformat(collected_at_raw)
    if collected_at.tzinfo is None:
        collected_at = collected_at.replace(tzinfo=UTC)

    now = datetime.now(UTC)
    device.last_seen_at = now
    db.add(Report(device_id=device.id, collected_at=collected_at, body=payload))
    await db.commit()

    return JSONResponse(status_code=202, content={"stored": True})
