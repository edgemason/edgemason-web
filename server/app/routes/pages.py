from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.db import get_db
from app.models import Device, Job, JobCandidate, Report
from app.templating import templates

router = APIRouter(tags=["pages"])


@router.get("/", response_class=HTMLResponse)
async def dashboard_page(
    request: Request,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    devices = (
        await db.execute(
            select(Device).where(Device.owner_id == user.id).order_by(Device.id.asc())
        )
    ).scalars().all()
    device_cards = []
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

    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {"user": user, "devices": device_cards},
    )


@router.get("/pair", response_class=HTMLResponse)
async def pair_page(request: Request, user: CurrentUser) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "pair.html",
        {"user": user},
    )


@router.get("/devices/{device_id}", response_class=HTMLResponse)
async def device_detail_fragment(
    device_id: int,
    request: Request,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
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
        {"user": user, "device": dev, "report": latest.body if latest else None},
    )


@router.get("/jobs", response_class=HTMLResponse)
async def jobs_list_page(
    request: Request,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    jobs_list = (
        await db.execute(
            select(Job)
            .where(Job.owner_id == user.id)
            .order_by(desc(Job.created_at), desc(Job.id))
        )
    ).scalars().all()
    return templates.TemplateResponse(
        request,
        "jobs_list.html",
        {"user": user, "jobs": jobs_list},
    )


@router.get("/jobs/new", response_class=HTMLResponse)
async def job_new_page(
    request: Request,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    devices = (
        await db.execute(
            select(Device).where(Device.owner_id == user.id).order_by(Device.id.asc())
        )
    ).scalars().all()
    return templates.TemplateResponse(
        request,
        "job_new.html",
        {"user": user, "devices": devices},
    )


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
async def job_detail_page(
    job_id: int,
    request: Request,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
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
        "job_detail.html",
        {"user": user, "job": job, "candidates": candidates},
    )


@router.get("/jobs/{job_id}/fragment", response_class=HTMLResponse)
async def job_detail_fragment(
    job_id: int,
    request: Request,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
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
        {"user": user, "job": job, "candidates": candidates},
    )
