from app.auth import current_user
from app.main import create_app
from tests.routes import api_routes

# The user's computer has no login: each of these checks the job's scan token itself.
AGENT_PATHS = {
    "/api/v1/agent/jobs/{job_id}",
    "/api/v1/agent/jobs/{job_id}/progress",
    "/api/v1/agent/jobs/{job_id}/inputs",
    "/api/v1/agent/jobs/{job_id}/candidates/{recipe}",
    "/api/v1/agent/jobs/{job_id}/candidates/{recipe}/outcome",
    "/api/v1/agent/jobs/{job_id}/fail",
}

ALLOWLIST_PATHS = AGENT_PATHS | {
    "/healthz",
    "/livez",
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
    app = create_app(start_cleanup=False)
    unprotected: list[str] = []

    routes = list(api_routes(app))
    # Guards against this test silently seeing no routes at all.
    assert "/api/v1/jobs" in {route.path for route in routes}
    assert {route.path for route in routes if route.path.startswith("/api/v1/agent/")} == AGENT_PATHS

    for route in routes:
        if route.path in ALLOWLIST_PATHS:
            continue
        deps = [dep.call for dep in route.dependant.dependencies]
        if current_user not in deps:
            unprotected.append(f"{','.join(sorted(route.methods or []))} {route.path}")

    assert unprotected == [], f"Routes missing Depends(current_user): {unprotected}"
