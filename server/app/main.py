import asyncio
from contextlib import asynccontextmanager
import uuid

from fastapi import FastAPI, Request

from app.config import Settings, get_settings
from app.db import create_engine_and_sessionmaker
from app.errors import ProblemError, problem_error_handler
from app.ratelimit import InMemorySlidingWindow
from app.routes import devices, jobs, pairing, reports, uploads, work
from app.schema import load_report_validator
from app.worker import run_worker_loop


def create_app(settings: Settings | None = None, start_worker: bool = True) -> FastAPI:
    cfg = settings or get_settings()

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
        request.state.request_id = str(uuid.uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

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
