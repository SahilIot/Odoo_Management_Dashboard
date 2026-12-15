"""Odoo Management Dashboard: LOCAL-ONLY DEVELOPMENT PROTOTYPE.

No authentication, no Odoo connection and no endpoints yet (Phase 1: structure only).
Start it only on the loopback interface:

    uvicorn app.main:app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

from fastapi import FastAPI


def create_app() -> FastAPI:
    return FastAPI(
        title="Odoo Management Dashboard (local prototype)",
        version="0.0.1",
        description="Local-only development prototype. No authentication. Read-only by design.",
    )


app = create_app()
