from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.models import Device, Job, JobCandidate, Report, User

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

router = APIRouter(tags=["pages"])


def _resolve_dev_user(request: Request) -> str | None:
    u = request.query_params.get("u", "").strip()
    if u:
        return u
    cookie_u = request.cookies.get("dev_user", "").strip()
    if cookie_u:
        return cookie_u
    header_u = request.headers.get("X-Dev-User", "").strip()
    if header_u:
        return header_u
    return None


@router.get("/", response_class=HTMLResponse)
async def dashboard_page(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    dev_user = _resolve_dev_user(request)
    if dev_user is None:
        response = templates.TemplateResponse(
            request,
            "dashboard.html",
            {"dev_user": None, "devices": []},
        )
        return response
    device_cards = []
    if dev_user:
        user = (
            await db.execute(select(User).where(User.handle == dev_user))
        ).scalar_one_or_none()
        if user is not None:
            devices = (
                await db.execute(
                    select(Device).where(Device.owner_id == user.id).order_by(Device.id.asc())
                )
            ).scalars().all()
            for dev in devices:
                latest = (
                    await db.execute(
                        select(Report)
                        .where(Report.device_id == dev.id)
                        .order_by(desc(Report.created_at), desc(Report.id))
                        .limit(1)
                    )
                ).scalar_one_or_none()
                status = "pending"
                findings = []
                if latest is not None and isinstance(latest.body, dict):
                    verdict = latest.body.get("verdict", {})
                    status = verdict.get("status", "pending")
                    findings = verdict.get("findings", [])
                device_cards.append(
                    {
                        "id": dev.id,
                        "name": dev.name,
                        "status": status,
                        "last_seen_at": dev.last_seen_at.isoformat() if dev.last_seen_at else None,
                        "findings": findings,
                    }
                )

    response = templates.TemplateResponse(
        request,
        "dashboard.html",
        {"dev_user": dev_user, "devices": device_cards},
    )
    if request.query_params.get("u", "").strip():
        response.set_cookie("dev_user", dev_user, httponly=True, samesite="lax")
    return response


@router.get("/pair", response_class=HTMLResponse)
async def pair_page(request: Request) -> HTMLResponse:
    dev_user = _resolve_dev_user(request)
    response = templates.TemplateResponse(
        request,
        "pair.html",
        {"dev_user": dev_user},
    )
    if request.query_params.get("u", "").strip() and dev_user:
        response.set_cookie("dev_user", dev_user, httponly=True, samesite="lax")
    return response


@router.get("/devices/{device_id}", response_class=HTMLResponse)
async def device_detail_fragment(
    device_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    dev_user = _resolve_dev_user(request)
    if not dev_user:
        raise HTTPException(status_code=401, detail="no_dev_user")
    user = (
        await db.execute(select(User).where(User.handle == dev_user))
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="Device not found")

    dev = (
        await db.execute(
            select(Device).where(Device.id == device_id, Device.owner_id == user.id)
        )
    ).scalar_one_or_none()
    if dev is None:
        raise HTTPException(status_code=404, detail="Device not found")

    latest = (
        await db.execute(
            select(Report)
            .where(Report.device_id == dev.id)
            .order_by(desc(Report.created_at), desc(Report.id))
            .limit(1)
        )
    ).scalar_one_or_none()

    return templates.TemplateResponse(
        request,
        "partials/device_detail.html",
        {"device": dev, "report": latest.body if latest else None},
    )


@router.get("/jobs", response_class=HTMLResponse)
async def jobs_list_page(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    dev_user = _resolve_dev_user(request)
    jobs_list = []
    if dev_user:
        user = (
            await db.execute(select(User).where(User.handle == dev_user))
        ).scalar_one_or_none()
        if user is not None:
            jobs_list = (
                await db.execute(
                    select(Job)
                    .where(Job.owner_id == user.id)
                    .order_by(desc(Job.created_at), desc(Job.id))
                )
            ).scalars().all()
    response = templates.TemplateResponse(
        request,
        "jobs_list.html",
        {"dev_user": dev_user, "jobs": jobs_list},
    )
    if request.query_params.get("u", "").strip() and dev_user:
        response.set_cookie("dev_user", dev_user, httponly=True, samesite="lax")
    return response


@router.get("/jobs/new", response_class=HTMLResponse)
async def job_new_page(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    dev_user = _resolve_dev_user(request)
    devices = []
    if dev_user:
        user = (
            await db.execute(select(User).where(User.handle == dev_user))
        ).scalar_one_or_none()
        if user is not None:
            devices = (
                await db.execute(
                    select(Device).where(Device.owner_id == user.id).order_by(Device.id.asc())
                )
            ).scalars().all()
    response = templates.TemplateResponse(
        request,
        "job_new.html",
        {"dev_user": dev_user, "devices": devices},
    )
    if request.query_params.get("u", "").strip() and dev_user:
        response.set_cookie("dev_user", dev_user, httponly=True, samesite="lax")
    return response


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
async def job_detail_page(
    job_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    dev_user = _resolve_dev_user(request)
    if not dev_user:
        raise HTTPException(status_code=401, detail="no_dev_user")
    user = (
        await db.execute(select(User).where(User.handle == dev_user))
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="Job not found")

    job = (
        await db.execute(select(Job).where(Job.id == job_id, Job.owner_id == user.id))
    ).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    candidates = (
        await db.execute(
            select(JobCandidate)
            .where(JobCandidate.job_id == job.id)
            .order_by(JobCandidate.id.asc())
        )
    ).scalars().all()

    response = templates.TemplateResponse(
        request,
        "job_detail.html",
        {"dev_user": dev_user, "job": job, "candidates": candidates},
    )
    if request.query_params.get("u", "").strip():
        response.set_cookie("dev_user", dev_user, httponly=True, samesite="lax")
    return response


@router.get("/jobs/{job_id}/fragment", response_class=HTMLResponse)
async def job_detail_fragment(
    job_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    dev_user = _resolve_dev_user(request)
    if not dev_user:
        raise HTTPException(status_code=401, detail="no_dev_user")
    user = (
        await db.execute(select(User).where(User.handle == dev_user))
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="Job not found")

    job = (
        await db.execute(select(Job).where(Job.id == job_id, Job.owner_id == user.id))
    ).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    candidates = (
        await db.execute(
            select(JobCandidate)
            .where(JobCandidate.job_id == job.id)
            .order_by(JobCandidate.id.asc())
        )
    ).scalars().all()

    return templates.TemplateResponse(
        request,
        "partials/job_status.html",
        {"dev_user": dev_user, "job": job, "candidates": candidates},
    )
