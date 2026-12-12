from typing import Annotated, NoReturn

from clerk_backend_api import Clerk
from clerk_backend_api.security.types import AuthenticateRequestOptions
from fastapi import Depends, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.upsert import upsert_user
from app.config import Settings, get_settings
from app.db import get_db
from app.models import User


def _get_clerk_client(settings: Settings) -> Clerk:
    return Clerk(bearer_auth=settings.clerk_secret_key or None)


def _reject(request: Request) -> NoReturn:
    accept = request.headers.get("accept", "")
    if "text/html" in accept:
        raise HTTPException(
            status_code=status.HTTP_307_TEMPORARY_REDIRECT,
            headers={"Location": "/sign-in"},
        )
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="not_signed_in",
    )


async def _resolve_email_from_clerk_user(clerk: Clerk, user_id: str) -> tuple[str, bool]:
    clerk_user = await clerk.users.get_async(user_id=user_id)
    primary_id = getattr(clerk_user, "primary_email_address_id", None)
    emails = getattr(clerk_user, "email_addresses", None) or []
    chosen = None
    for entry in emails:
        if getattr(entry, "id", None) == primary_id:
            chosen = entry
            break
    if chosen is None and emails:
        chosen = emails[0]
    if chosen is None:
        return "", False
    email = getattr(chosen, "email_address", "") or ""
    verification = getattr(chosen, "verification", None)
    verified = getattr(verification, "status", None) == "verified"
    return email, verified


async def current_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User:
    settings = getattr(request.app.state, "settings", None) or get_settings()
    clerk = _get_clerk_client(settings)

    request_state = await run_in_threadpool(
        clerk.authenticate_request,
        request,
        AuthenticateRequestOptions(
            authorized_parties=settings.clerk_authorized_parties,
        ),
    )
    if not request_state.is_signed_in:
        _reject(request)

    claims = request_state.payload or {}
    clerk_user_id = claims.get("sub")
    if not clerk_user_id:
        _reject(request)

    if "email_verified" in claims and "email" in claims:
        email = claims["email"]
        email_verified = bool(claims["email_verified"])
    else:
        email, email_verified = await _resolve_email_from_clerk_user(clerk, clerk_user_id)

    if not email_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="email_not_verified",
        )

    return await upsert_user(
        db,
        clerk_user_id=clerk_user_id,
        email=email,
        email_verified=True,
    )


CurrentUser = Annotated[User, Depends(current_user)]
