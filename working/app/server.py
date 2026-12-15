"""Dashboard backend entry point (separate from the frozen ``app.main`` stub).

``create_app`` assembles the application from already-validated settings. It reads no environment and
opens no database connection when the app is created. Routes:

* ``/auth/*`` and ``/admin/*``  authentication and administration (see app/api); they need the database.
* ``/purchases/*``          read-only Purchase dashboard (GET only; department-scoped, reads the local cache only).
* ``GET /health``        liveness: the process is up. Never touches the database.
* ``GET /health/ready``  readiness: runs ``SELECT 1`` on the configured PostgreSQL database. Any
                         problem (not configured, unreachable, wrong password, timeout) returns the same
                         generic 503, with no detail from the database or the address.

The database engine is created lazily, only when readiness is requested and a database address is
configured, through the existing ``app.db.session.make_engine``. It is disposed when the app shuts down.
``serve`` refuses any bind address except 127.0.0.1.
"""
from __future__ import annotations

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

from app.config import assert_loopback
from app.api import admin as admin_routes
from app.api import auth as auth_routes
from app.api import purchases as purchase_routes
from app.auth.tokens import DEFAULT_TTL_SECONDS
from app.core import log as safe_log
from app.core.settings import DashboardSettings
from app.db.session import make_engine

EngineFactory = Callable[[str], Engine]
_NO_STORE = {"Cache-Control": "no-store"}
_UNAVAILABLE = {"status": "unavailable"}


class _EngineHolder:
    """Creates the engine on first use and disposes it once. Holds no credentials beyond the engine."""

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


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


_QUIET_ROUTES = frozenset({"/health", "/health/ready"})
_GENERIC_500 = b'{"detail":"Internal server error"}'


class RequestLogMiddleware:
    """Pure ASGI middleware: one safe line per request (method, route template, status, duration).

    Also the catch-all for unexpected exceptions: the client gets a generic 500 and only the exception CLASS
    NAME is recorded. ``HTTPException`` and the registered handlers (validation, database) are dealt with
    further in, so 401, 403, 404 and 422 responses are never altered. Nothing here can make a request fail:
    every log call is guarded and never raises.
    """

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
               clock: Callable[[], datetime] = _utcnow, token_ttl_seconds: int = DEFAULT_TTL_SECONDS) -> FastAPI:
    holder = _EngineHolder(settings, engine_factory)

    safe_log.configure_logs(settings.log_level, settings.log_file)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        safe_log.protect_uvicorn_loggers()        # uvicorn has finished its own setup by now
        safe_log.log_event("app", 20, "app_started", environment=settings.environment,
                           docs=settings.docs_enabled, db_configured=settings.database_url is not None)
        try:
            yield
        finally:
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
    app.state.token_ttl_seconds = token_ttl_seconds

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError):
        # Never echo the submitted input: it may contain a password.
        errors = [{"loc": [str(p) for p in e.get("loc", ())], "msg": str(e.get("msg", "")), "type": str(e.get("type", ""))}
                  for e in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)

    @app.exception_handler(SQLAlchemyError)
    async def _database_error(request: Request, exc: SQLAlchemyError):
        safe_log.log_event("db", 40, "database_error", method=safe_log.safe_method(request.scope.get("method")),
                           route=safe_log.route_template(request.scope), error_type=safe_log.exception_type(exc))
        return JSONResponse({"detail": "Service unavailable"}, status_code=503)

    app.add_middleware(RequestLogMiddleware)
    app.include_router(auth_routes.router)
    app.include_router(admin_routes.router)
    app.include_router(purchase_routes.router)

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


def serve(settings: DashboardSettings) -> None:  # pragma: no cover - thin wrapper, tested with a stub
    import uvicorn

    host = assert_loopback(settings.bind_host)
    uvicorn.run(create_app(settings), host=host, port=settings.port, access_log=False,
                log_config=safe_log.uvicorn_log_config())
