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


def create_app(settings: DashboardSettings, *, engine_factory: EngineFactory = make_engine,
               clock: Callable[[], datetime] = _utcnow, token_ttl_seconds: int = DEFAULT_TTL_SECONDS) -> FastAPI:
    holder = _EngineHolder(settings, engine_factory)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            yield
        finally:
            holder.dispose()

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
    async def _database_error(_: Request, exc: SQLAlchemyError):
        return JSONResponse({"detail": "Service unavailable"}, status_code=503)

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
        except Exception:  # deliberately generic: nothing from the driver or the address is exposed
            return JSONResponse(_UNAVAILABLE, status_code=503, headers=_NO_STORE)
        return JSONResponse({"status": "ready"}, headers=_NO_STORE)

    return app


def serve(settings: DashboardSettings) -> None:  # pragma: no cover - thin wrapper, tested with a stub
    import uvicorn

    host = assert_loopback(settings.bind_host)
    uvicorn.run(create_app(settings), host=host, port=settings.port)
