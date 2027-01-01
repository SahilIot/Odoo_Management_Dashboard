# Dashboard overview: the key figures and everything the nine cards show, in one answer. Read-only, from the synchronised data only.
from __future__ import annotations
from datetime import datetime
from typing import Literal
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session
from app.api.common import NO_STORE
from app.api.deps import get_now, get_session
from app.api.job_work import JobWorkFigures, figures_of as job_work_figures_of
from app.api.purchase_access import require_purchase_access
from app.api.purchase_rfqs import RfqFigures, figures_of
from app.auth.service import Principal
from app.purchases import open_transfers, overview
from app.purchases.list_cache import ReceiptListCache
from app.purchases.receipts import _iso

router = APIRouter(tags=["dashboard-overview"])
Check = Literal["ok", "not_synced", "not_confirmed"]

class OverviewList(BaseModel):
    key: Literal["nem", "backorder", "ready", "aging", "gr", "dropship", "returns", "rfq", "jobwork"]
    severity: Literal["critical", "overdue"]
    total: int                                 # as in the list itself
    counted: int                               # records it adds to the overview's total; the others are counted by another list
    problem: Literal["not_synced", "not_confirmed", "truncated"] | None
    as_of: str | None

class DropshipCard(BaseModel):
    synced: bool
    last_failed: bool
    oldest_seconds: int | None

class AlertSync(BaseModel):
    company: str
    synced: Literal["yes", "no", "unknown"]
    last_failed: bool

class ReturnsCard(BaseModel):
    nei_total: int
    nem_total: int
    unreadable: int
    nei_check: Check
    nem_check: Check

class OverviewOut(BaseModel):
    total: int                                 # critical + overdue: each record once
    critical: int
    overdue: int
    unverified: int                            # not part of the total
    lists: list[OverviewList]
    backorder_unavailable: int                 # Ready receipts without a Waiting-to-Ready date: not part of any total
    backorder_synced: bool                     # the rest repeats what the lists' own answers say, for the cards
    dropship: DropshipCard
    aging_sync: list[AlertSync]
    returns: ReturnsCard
    rfq: RfqFigures
    job_work: JobWorkFigures
    confirmed_at: str | None                   # the oldest of the last successful syncs; null until every model was read completely once
    versions: dict[str, int]                   # as in the sync status: it tells whether newer data has been stored since

@router.get("/overview", response_model=OverviewOut)
def dashboard_overview(response: Response, principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
                       now: datetime = Depends(get_now), cache: ReceiptListCache = Depends(open_transfers.get_cache)) -> OverviewOut:
    response.headers.update(NO_STORE)
    found = overview.read(session, principal.scope, now, cache)
    d = found.details
    return OverviewOut(
        total=found.total, critical=found.critical, overdue=found.overdue, unverified=found.unverified,
        lists=[OverviewList(key=s.key, severity=s.severity, total=s.total, counted=s.counted, problem=s.problem, as_of=_iso(s.as_of)) for s in found.lists],
        backorder_unavailable=d.backorder_unavailable, backorder_synced=d.backorder_synced, dropship=DropshipCard(synced=d.dropship_synced, last_failed=d.dropship_failed, oldest_seconds=d.dropship_oldest_seconds),
        aging_sync=[AlertSync(company=c.company, synced=c.synced, last_failed=c.last_failed) for c in d.aging_sync],
        returns=ReturnsCard(nei_total=d.return_totals["NEI"], nem_total=d.return_totals["NEM"], unreadable=d.returns_unreadable,
                            nei_check=d.return_checks["NEI"], nem_check=d.return_checks["NEM"]),
        rfq=figures_of(d.rfq, d.rfq_undated),
        job_work=job_work_figures_of(d.job_work),
        confirmed_at=_iso(found.confirmed_at), versions=found.versions)
