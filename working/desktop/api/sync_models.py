# The state of the shared Odoo sync, as the service reports it.
from __future__ import annotations
from dataclasses import dataclass
from typing import Any
from desktop.api.errors import UnexpectedResponse
from desktop.api.models import _mapping, _need
from desktop.api.purchase_models import _count

NOT_SYNCED, SYNCING, SYNCED, FAILED, PARTIAL, STALE = "not_synced", "syncing", "synced", "failed", "partial", "stale"
STATES = (NOT_SYNCED, SYNCING, SYNCED, FAILED, PARTIAL, STALE)
RECEIPTS, QUALITY, ORDERS = "receipts", "quality", "orders"
AREAS = (RECEIPTS, QUALITY, ORDERS)
REQUESTED, RUNNING, RECENT, UNAVAILABLE = "requested", "running", "recent", "unavailable"
RESULTS = (REQUESTED, RUNNING, RECENT, UNAVAILABLE)

@dataclass(frozen=True)
class SyncStatus:
    state: str
    automatic: bool
    note: str | None
    last_success: str | None
    next_at: str | None
    running: str | None
    seen: int
    expected: int | None
    inserted: int
    updated: int
    error: str | None
    stale: bool
    versions: tuple[tuple[str, int], ...]                # (area, number): the number changes when the data of the area may have changed

def _one_of(value: Any, allowed: tuple[str, ...]) -> str:
    if value not in allowed:
        raise UnexpectedResponse()
    return value

def parse_sync_status(data: Any) -> SyncStatus:
    d = _mapping(data)
    versions = _mapping(d.get("versions"))
    return SyncStatus(state=_one_of(_need(d, "state", str), STATES), automatic=_need(d, "automatic", bool), note=_need(d, "note", str, optional=True),
                      last_success=_need(d, "last_success", str, optional=True), next_at=_need(d, "next_at", str, optional=True),
                      running=None if d.get("running") is None else _one_of(_need(d, "running", str), AREAS), seen=_count(d, "seen"),
                      expected=None if d.get("expected") is None else _count(d, "expected"), inserted=_count(d, "inserted"), updated=_count(d, "updated"),
                      error=_need(d, "error", str, optional=True), stale=_need(d, "stale", bool), versions=tuple((a, _count(versions, a)) for a in AREAS))

def parse_refresh(data: Any) -> tuple[str, SyncStatus]:
    d = _mapping(data)
    return _one_of(_need(d, "result", str), RESULTS), parse_sync_status(d.get("status"))
