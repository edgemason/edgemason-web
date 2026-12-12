from fastapi.routing import APIRoute

from app.auth import current_user
from app.main import create_app

ALLOWLIST_PATHS = {
    "/sign-in",
    "/healthz",
    # Pi device-code / device-token endpoints
    "/api/v1/device/code",
    "/api/v1/device/token",
    "/api/v1/devices/{device_id}/reports",
    "/api/v1/devices/{device_id}/work",
    "/api/v1/jobs/{job_id}/candidates/{candidate_id}/artifact",
    "/api/v1/jobs/{job_id}/inputs",
    "/api/v1/jobs/{job_id}/candidates/{candidate_id}/measurement",
    # FastAPI built-in docs/schema routes
    "/openapi.json",
    "/docs",
    "/docs/oauth2-redirect",
    "/redoc",
}


def test_every_route_is_allowlisted_or_requires_current_user() -> None:
    app = create_app(start_worker=False)
    unprotected: list[str] = []

    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        if route.path in ALLOWLIST_PATHS:
            continue
        deps = [dep.call for dep in route.dependant.dependencies]
        if current_user not in deps:
            unprotected.append(f"{','.join(sorted(route.methods or []))} {route.path}")

    assert unprotected == [], f"Routes missing Depends(current_user): {unprotected}"
