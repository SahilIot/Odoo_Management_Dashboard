
from __future__ import annotations

from fastapi import FastAPI


def create_app() -> FastAPI:
    return FastAPI(
        title="Odoo Management Dashboard (local prototype)",
        version="0.0.1",
        description="Local-only development prototype. No authentication. Read-only by design.",
    )


app = create_app()
