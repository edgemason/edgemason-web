import uuid

from fastapi import Request
from fastapi.responses import JSONResponse


class ProblemError(Exception):
    def __init__(
        self,
        status_code: int,
        error: str,
        error_description: str = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.error = error
        self.error_description = error_description or error
        self.headers = headers
        super().__init__(self.error_description)


def rate_limited(error: str, description: str, retry_after: int) -> ProblemError:
    return ProblemError(
        429,
        error,
        description,
        headers={"Retry-After": str(max(1, int(retry_after)))},
    )


def get_request_id(request: Request) -> str:
    rid = getattr(request.state, "request_id", None)
    if not rid:
        rid = str(uuid.uuid4())
        request.state.request_id = rid
    return rid


async def problem_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, ProblemError):
        raise exc

    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": exc.error,
            "error_description": exc.error_description,
            "request_id": get_request_id(request),
        },
        headers=exc.headers,
        media_type="application/problem+json",
    )
