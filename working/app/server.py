# Main application entry
from __future__ import annotations
import re
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Callable
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker
from app.config import assert_loopback
from app.api import admin as admin_routes
from app.api import auth as auth_routes
from app.api import projects as project_routes
from app.api import purchases as purchase_routes
from app.api import sync as sync_routes
from app.auth import passwords
from app.auth.tokens import DEFAULT_TTL_SECONDS
from app.core import log as safe_log
from app.core.http_guard import BodyLimitMiddleware, HostAllowListMiddleware, SecurityHeadersMiddleware
from app.core.settings import ENV_DEVELOPMENT, DashboardSettings
from app.db.session import make_engine
from app.sync.autosync_settings import AutoSyncSettings, refused_outside_test
from app.sync.scheduler import AutoSync

EngineFactory = Callable[[str], Engine]
_NO_STORE = {"Cache-Control": "no-store"}
_UNAVAILABLE = {"status": "unavailable"}

class _EngineHolder:
    def __init__(self, settings: DashboardSettings, factory: EngineFactory):
        self._settings, self._factory = settings, factory
        self._engine: Engine | None = None
        self._lock = threading.Lock()

    def get(self) -> Engine | None:
        url = self._settings.database_url
        if url is None:
            return None
        with self._lock:
            if self._engine is None:
                self._engine = self._factory(url)
            return self._engine

    def dispose(self) -> None:
        with self._lock:
            engine, self._engine = self._engine, None
        if engine is not None:
            engine.dispose()

# A rejected request is described briefly: never the submitted values, and never more than a small fixed size.
_MAX_ERRORS, _MAX_LOC_PARTS, _MAX_TEXT = 10, 6, 200
_FIELD_NAME = re.compile(r"[A-Za-z0-9_]{1,64}")

def _safe_error(error: dict) -> dict:
    loc = [str(p) if _FIELD_NAME.fullmatch(str(p)) else "<omitted>" for p in error.get("loc", ())[:_MAX_LOC_PARTS]]
    return {"loc": loc, "msg": str(error.get("msg", ""))[:_MAX_TEXT], "type": str(error.get("type", ""))[:_MAX_TEXT]}

def _utcnow() -> datetime:
    return datetime.now(timezone.utc)

_QUIET_ROUTES = frozenset({"/health", "/health/ready", "/sync/heartbeat", "/projects/status"})
_GENERIC_500 = b'{"detail":"Internal server error"}'

class RequestLogMiddleware:

    def __init__(self, app):
        self.app = app
    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        start = time.perf_counter()
        state = {"status": 0, "started": False}

        async def send_wrapper(message):
            if message.get("type") == "http.response.start":
                state["started"] = True
                state["status"] = message.get("status") if isinstance(message.get("status"), int) else 0
            await send(message)
        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            safe_log.log_event("http", 40, "unhandled_error", method=safe_log.safe_method(scope.get("method")),
                               route=safe_log.route_template(scope), error_type=safe_log.exception_type(exc))
            if not state["started"]:
                state["status"] = 500
                await send({"type": "http.response.start", "status": 500, "headers": [
                    (b"content-type", b"application/json"), (b"content-length", str(len(_GENERIC_500)).encode()),
                    (b"cache-control", b"no-store")]})
                await send({"type": "http.response.body", "body": _GENERIC_500})
        self._record(scope, state["status"], start)

    @staticmethod
    def _record(scope, status: int, start: float) -> None:
        route = safe_log.route_template(scope)
        if status >= 500:
            level = 40
        elif status >= 400:
            level = 30
        elif route in _QUIET_ROUTES:
            level = 10
        else:
            level = 20
        safe_log.log_event("http", level, "request", method=safe_log.safe_method(scope.get("method")), route=route,
                           status=status, duration_ms=safe_log.elapsed_ms(start))

def create_app(settings: DashboardSettings, *, engine_factory: EngineFactory = make_engine,
               clock: Callable[[], datetime] = _utcnow, token_ttl_seconds: int = DEFAULT_TTL_SECONDS,
               auto_sync: AutoSyncSettings | None = None) -> FastAPI:
    holder = _EngineHolder(settings, engine_factory)

    def sessions() -> sessionmaker | None:
        engine = holder.get()
        return sessionmaker(engine, expire_on_commit=False) if engine is not None else None
    auto_sync = auto_sync or AutoSyncSettings()
    if auto_sync.enabled and settings.environment != ENV_DEVELOPMENT:
        auto_sync = refused_outside_test()        # whoever starts the application: production never syncs by itself, over HTTP or HTTPS
    scheduler = AutoSync(auto_sync, sessions, clock=clock)

    safe_log.configure_logs(settings.log_level, settings.log_file)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        safe_log.protect_uvicorn_loggers()        # uvicorn has finished its own setup by now
        safe_log.log_event("app", 20, "app_started", environment=settings.environment,
                           docs=settings.docs_enabled, db_configured=settings.database_url is not None)
        scheduler.start()                         # does nothing unless automatic sync is switched on and fully configured
        try:
            yield
        finally:
            scheduler.stop()
            holder.dispose()
            safe_log.log_event("app", 20, "app_stopped")

    docs = settings.docs_enabled
    app = FastAPI(
        title="Odoo Management Dashboard",
        version="0.1.0",
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine_holder = holder
    app.state.clock = clock
    app.state.auto_sync = scheduler
    app.state.token_ttl_seconds = token_ttl_seconds

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError):
        # Never echo the submitted input: it may contain a password.
        return JSONResponse({"detail": [_safe_error(e) for e in exc.errors()[:_MAX_ERRORS]]}, status_code=422)

    @app.exception_handler(passwords.HashingBusy)
    async def _hashing_busy(request: Request, _exc: passwords.HashingBusy):
        safe_log.log_event("auth", 30, "hashing_busy", method=safe_log.safe_method(request.scope.get("method")),
                           route=safe_log.route_template(request.scope))
        return JSONResponse({"detail": "Service unavailable"}, status_code=503)

    @app.exception_handler(SQLAlchemyError)
    async def _database_error(request: Request, exc: SQLAlchemyError):
        safe_log.log_event("db", 40, "database_error", method=safe_log.safe_method(request.scope.get("method")),
                           route=safe_log.route_template(request.scope), error_type=safe_log.exception_type(exc))
        return JSONResponse({"detail": "Service unavailable"}, status_code=503)

    # The last one added runs first: headers, then request log, then Host check, then body limit.
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(HostAllowListMiddleware)
    app.add_middleware(RequestLogMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.include_router(auth_routes.router)
    app.include_router(admin_routes.router)
    app.include_router(purchase_routes.router)
    app.include_router(sync_routes.router)
    app.include_router(project_routes.router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready():
        try:
            engine = holder.get()
            if engine is None:
                return JSONResponse(_UNAVAILABLE, status_code=503, headers=_NO_STORE)
            with engine.connect() as connection:  # connection is always returned to the pool
                connection.execute(text("SELECT 1")).scalar_one()
        except Exception as exc:  # deliberately generic: nothing from the driver or the address is exposed
            safe_log.log_event("db", 30, "readiness_failed", error_type=safe_log.exception_type(exc))
            return JSONResponse(_UNAVAILABLE, status_code=503, headers=_NO_STORE)
        return JSONResponse({"status": "ready"}, headers=_NO_STORE)

    return app

def serve(settings: DashboardSettings, auto_sync: AutoSyncSettings | None = None) -> None:  # pragma: no cover - thin wrapper, tested with a stub
    import uvicorn

    host = assert_loopback(settings.bind_host)
    uvicorn.run(create_app(settings, auto_sync=auto_sync), host=host, port=settings.port, access_log=False, server_header=False,
                log_config=safe_log.uvicorn_log_config())