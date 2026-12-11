from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.config import get_settings
from app.templating import templates

router = APIRouter(tags=["auth"])


@router.get("/sign-in", response_class=HTMLResponse)
async def sign_in(request: Request) -> HTMLResponse:
    settings = getattr(request.app.state, "settings", None) or get_settings()
    return templates.TemplateResponse(
        request,
        "sign_in.html",
        {
            "publishable_key": settings.clerk_publishable_key,
            "frontend_api": settings.clerk_frontend_api,
        },
    )
