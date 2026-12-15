"""Dashboard backend entry point (separate from the frozen ``app.main`` stub).

``create_app`` only assembles the application from already-validated settings. It does not read the
environment, connect to a database or contact Odoo. The only route is ``/health``, which returns no
business data. ``serve`` refuses any bind address except 127.0.0.1, so the backend is never exposed to
the company network.
"""
from __future__ import annotations

from fastapi import FastAPI

from app.config import assert_loopback
from app.core.settings import DashboardSettings


def create_app(settings: DashboardSettings) -> FastAPI:
    docs = settings.docs_enabled
    app = FastAPI(
        title="Odoo Management Dashboard",
        version="0.1.0",
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = settings

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


def serve(settings: DashboardSettings) -> None:  # pragma: no cover - thin wrapper, tested with a stub
    import uvicorn

    host = assert_loopback(settings.bind_host)
    uvicorn.run(create_app(settings), host=host, port=settings.port)
