import asyncio
from contextlib import asynccontextmanager
import logging
import time
import uuid

from fastapi import FastAPI, Request

from app.config import Settings, get_settings
from app.db import create_engine_and_sessionmaker
from app.errors import ProblemError, problem_error_handler
from app.logs import log_event, request_id_var, setup_logging
from app.ratelimit import InMemorySlidingWindow
from app.routes import devices, jobs, pairing, reports, uploads, work
from app.schema import load_report_validator
from app.worker import run_worker_loop


def create_app(settings: Settings | None = None, start_worker: bool = True) -> FastAPI:
    cfg = settings or get_settings()
    setup_logging(cfg)
    http_logger = logging.getLogger("app.http")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine, session_maker = create_engine_and_sessionmaker(cfg.database_url)
        wakeup = asyncio.Event()
        app.state.settings = cfg
        app.state.engine = engine
        app.state.session_maker = session_maker
        app.state.report_validator = load_report_validator(cfg.schema_path)
        app.state.worker_wakeup = wakeup
        worker_task = (
            asyncio.create_task(run_worker_loop(session_maker, cfg.artifact_dir, wakeup))
            if start_worker
            else None
        )
        try:
            yield
        finally:
            if worker_task is not None:
                worker_task.cancel()
                try:
                    await worker_task
                except asyncio.CancelledError:
                    pass
            await engine.dispose()

    app = FastAPI(title="EdgeMason Server", lifespan=lifespan)
    app.state.settings = cfg
    app.state.rate_limiter = InMemorySlidingWindow(max_keys=cfg.rl_max_keys)
    app.state.upload_inflight = {}
    app.state.upload_inflight_lock = asyncio.Lock()

    @app.middleware("http")
    async def attach_request_id(request: Request, call_next):
        rid = str(uuid.uuid4())
        request.state.request_id = rid
        token = request_id_var.set(rid)
        t0 = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers["X-Request-ID"] = rid
            return response
        finally:
            duration_ms = round((time.perf_counter() - t0) * 1000, 1)
            path = request.url.path
            if not (path in ("/livez", "/healthz") and status == 200):
                log_event(
                    http_logger,
                    logging.ERROR if status >= 500 else logging.INFO,
                    "http_request",
                    f"{request.method} {path} -> {status}",
                    method=request.method,
                    path=path,
                    status=status,
                    duration_ms=duration_ms,
                )
            request_id_var.reset(token)

    app.add_exception_handler(ProblemError, problem_error_handler)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(pairing.router)
    app.include_router(reports.router)
    app.include_router(devices.router)
    app.include_router(uploads.router)
    app.include_router(jobs.router)
    app.include_router(work.router)
    return app


app = create_app()
