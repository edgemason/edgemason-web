import asyncio
from contextlib import asynccontextmanager
import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.config import Settings, get_settings
from app.db import create_engine_and_sessionmaker
from app.errors import ProblemError, problem_error_handler, rate_limited
from app.logs import log_event, request_id_var, setup_logging
from app.ratelimit import InMemorySlidingWindow, check, client_ip, ip_key
from app.routes import agent, devices, jobs, pairing, reports, uploads, work
from app.schema import load_report_validator
from app.storage import ensure_artifact_dirs, sweep_stale_tmp
from app.worker import run_worker_loop


# The server-side optimizer is switched off: the user's computer does that work (P10),
# and it would fail every new job, which has no files. It goes away with the old code.
def create_app(settings: Settings | None = None, start_worker: bool = False) -> FastAPI:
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
        ensure_artifact_dirs(cfg.artifact_dir)
        sweep_stale_tmp(cfg.artifact_dir, max_age_hours=cfg.unused_upload_ttl_hours)
        worker_task = (
            asyncio.create_task(
                run_worker_loop(
                    session_maker,
                    cfg.artifact_dir,
                    wakeup,
                    unused_upload_ttl_hours=cfg.unused_upload_ttl_hours,
                )
            )
            if start_worker
            else None
        )
        app.state.worker_task = worker_task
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
    app.state.worker_task = None
    app.state.worker_stopped_logged = False
    health_logger = logging.getLogger("app.health")

    def _worker_state() -> str:
        task = getattr(app.state, "worker_task", None)
        if task is None:
            return "disabled"
        if not task.done():
            return "ok"
        if not getattr(app.state, "worker_stopped_logged", False):
            app.state.worker_stopped_logged = True
            exc = task.exception() if not task.cancelled() else None
            exc_info = (type(exc), exc, exc.__traceback__) if exc is not None else None
            health_logger.error(
                "Background worker task stopped unexpectedly",
                exc_info=exc_info,
                extra={"event": "worker_stopped"},
            )
        return "stopped"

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

    @app.get("/livez")
    async def livez():
        worker = _worker_state()
        if worker == "stopped":
            return JSONResponse(status_code=503, content={"status": "error", "worker": "stopped"})
        return {"status": "ok", "worker": worker}

    @app.get("/healthz")
    async def healthz(request: Request):
        cur_settings = request.app.state.settings
        ip = client_ip(request, cur_settings.trusted_proxies)
        dec = check(
            request,
            "healthz",
            "ip",
            ip,
            ip_key("healthz", ip),
            cur_settings.rl_healthz_per_min,
            60,
        )
        if not dec.allowed:
            raise rate_limited("rate_limited", "Too many healthz requests", dec.retry_after)

        worker = _worker_state()

        async def _check_db() -> None:
            async with request.app.state.session_maker() as session:
                res = await session.execute(text("SELECT 1"))
                if res.scalar_one() != 1:
                    raise RuntimeError("Unexpected SELECT 1 result")

        t0 = time.perf_counter()
        try:
            await asyncio.wait_for(_check_db(), timeout=cur_settings.healthz_db_timeout_s)
        except TimeoutError as exc:
            health_logger.warning(
                "Healthcheck DB timeout",
                exc_info=exc,
                extra={
                    "event": "healthcheck_failed",
                    "fields": {"db": "timeout", "worker": worker, "error_type": type(exc).__name__},
                },
            )
            return JSONResponse(
                status_code=503,
                content={"status": "error", "db": "timeout", "worker": worker},
            )
        except Exception as exc:
            health_logger.warning(
                "Healthcheck DB unreachable",
                exc_info=exc,
                extra={
                    "event": "healthcheck_failed",
                    "fields": {
                        "db": "unreachable",
                        "worker": worker,
                        "error_type": type(exc).__name__,
                    },
                },
            )
            return JSONResponse(
                status_code=503,
                content={"status": "error", "db": "unreachable", "worker": worker},
            )

        db_latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        if worker == "stopped":
            return JSONResponse(
                status_code=503,
                content={
                    "status": "error",
                    "db": "ok",
                    "db_latency_ms": db_latency_ms,
                    "worker": "stopped",
                },
            )
        return {
            "status": "ok",
            "db": "ok",
            "db_latency_ms": db_latency_ms,
            "worker": worker,
        }

    app.include_router(pairing.router)
    app.include_router(reports.router)
    app.include_router(devices.router)
    app.include_router(uploads.router)
    app.include_router(jobs.router)
    app.include_router(work.router)
    app.include_router(agent.router)
    return app


app = create_app()
