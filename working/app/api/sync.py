# Sync status for the desktop application, and the sign that it is still open. Nothing here talks to Odoo.
from __future__ import annotations
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Literal
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from app.api.common import NO_STORE
from app.api.deps import get_now, get_session
from app.api.purchase_access import require_purchase_access
from app.auth.service import Principal
from app.core import log as safe_log
from app.purchases.receipts import _iso
from app.sync import activity, status
from app.sync.autosync_settings import AutoSyncSettings

router = APIRouter(prefix="/sync", tags=["sync"])
MANUAL_EVERY = timedelta(minutes=1)              # at most one requested Odoo sync per minute, for all users together

class SyncStatusOut(BaseModel):
    state: Literal["not_synced", "syncing", "synced", "failed", "partial", "stale"]
    automatic: bool
    note: str | None
    last_success: str | None
    next_at: str | None
    running: Literal["receipts", "quality", "orders"] | None
    seen: int
    expected: int | None
    inserted: int
    updated: int
    error: str | None
    stale: bool
    versions: dict[str, int]

class RefreshOut(BaseModel):
    result: Literal["requested", "running", "recent", "unavailable"]
    status: SyncStatusOut

def _settings(request: Request) -> tuple[AutoSyncSettings, datetime | None]:
    auto = getattr(request.app.state, "auto_sync", None)
    if auto is None:
        return AutoSyncSettings(), None
    return (replace(auto.settings, problem=auto.problem) if auto.problem else auto.settings), auto.started_at

def _summary(session: Session, settings: AutoSyncSettings, since: datetime | None, now: datetime) -> tuple[status.SyncStatus, SyncStatusOut]:
    found = status.summary(session, settings, now, since=since)
    return found, SyncStatusOut(state=found.state, automatic=found.automatic, note=found.note, last_success=_iso(found.last_success_at),
                                next_at=_iso(found.next_at), running=found.running, seen=found.seen, expected=found.expected, inserted=found.inserted,
                                updated=found.updated, error=found.error, stale=found.stale, versions=found.versions)

def _try(session: Session, action) -> bool:
    try:
        action()
        return True
    except SQLAlchemyError as exc:
        session.rollback()
        safe_log.log_event("db", 30, "session_tracking_failed", error_type=safe_log.exception_type(exc))
        return False

def _without_tracking(settings: AutoSyncSettings) -> AutoSyncSettings:
    return replace(settings, problem="Open applications cannot be tracked. Is database migration 0008 installed?")

@router.post("/heartbeat", response_model=SyncStatusOut)
def heartbeat(request: Request, response: Response, principal: Principal = Depends(require_purchase_access),
              session: Session = Depends(get_session), now: datetime = Depends(get_now)) -> SyncStatusOut:
    response.headers.update(NO_STORE)
    settings, since = _settings(request)
    if settings.ready and not _try(session, lambda: activity.heartbeat(session, principal.token_jti, principal.user_id)):
        settings = _without_tracking(settings)
    return _summary(session, settings, since, now)[1]

@router.post("/refresh", response_model=RefreshOut)
def refresh(request: Request, response: Response, principal: Principal = Depends(require_purchase_access),
            session: Session = Depends(get_session), now: datetime = Depends(get_now)) -> RefreshOut:
    response.headers.update(NO_STORE)
    settings, since = _settings(request)
    found, shown = _summary(session, settings, since, now)
    if not found.automatic:
        return RefreshOut(result="unavailable", status=shown)
    if not _try(session, lambda: activity.heartbeat(session, principal.token_jti, principal.user_id)):
        return RefreshOut(result="unavailable", status=_summary(session, _without_tracking(settings), since, now)[1])
    if found.state == status.SYNCING:
        return RefreshOut(result="running", status=shown)
    last = status.last_start(session)
    if last is not None and now - last < MANUAL_EVERY:
        return RefreshOut(result="recent", status=shown)
    asked = _try(session, lambda: activity.request_refresh(session, principal.token_jti))
    return RefreshOut(result="requested" if asked else "unavailable", status=shown)
