# Dashboard overview: totals, the most urgent records, and one line per list. Read-only, from the synchronised data only.
from __future__ import annotations
from datetime import datetime
from typing import Literal
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session
from app.api.common import NO_STORE, LinkInfo, Ref, link_base, link_info, to_ref
from app.api.deps import get_now, get_session
from app.api.purchase_access import require_purchase_access
from app.auth.service import Principal
from app.purchases import backorders, dropship, gr_aging, material_returns, nem_delays, overview
from app.purchases.links import ALERT_MODEL, build_alert_url, build_receipt_url

router = APIRouter(tags=["dashboard-overview"])
ListKey = Literal["nem", "backorder", "ready", "aging", "gr", "dropship", "returns"]
Severity = Literal["critical", "overdue"]

class OverviewRecord(BaseModel):
    model: Literal["stock.picking", "quality.alert"]
    id: int
    number: str | None
    company: str | None
    supplier: Ref | None
    severity: Severity
    lists: list[ListKey]                       # every list that shows the record; the first one counts it
    status: str
    age_seconds: int | None                    # null when the starting moment is not known
    age_from: Literal["created", "stage_entry", "ready_since", "scheduled"]
    delay_count: int | None                    # Delayed Orders only
    verified: bool                             # false: a quality alert whose age stops at its last confirmation
    record_url: str | None

class OverviewList(BaseModel):
    key: ListKey
    severity: Severity
    total: int                                 # as on the list's card
    counted: int                               # records it adds to the overview's total; the others are counted by another list
    problem: Literal["not_synced", "not_confirmed", "truncated"] | None
    first: OverviewRecord | None               # its first record that is not among the most urgent ones

class OverviewOut(BaseModel):
    total: int                                 # critical + overdue: each record once
    critical: int
    overdue: int
    unverified: int                            # not part of the total
    action: list[OverviewRecord]
    lists: list[OverviewList]
    link: LinkInfo

def _caches(nem=Depends(nem_delays.get_nem_cache), backorder=Depends(backorders.get_backorder_cache), gr=Depends(gr_aging.get_gr_cache),
            drop=Depends(dropship.get_dropship_cache), returns=Depends(material_returns.get_material_return_cache)) -> overview.Caches:
    return overview.Caches(nem=nem, backorder=backorder, gr=gr, dropship=drop, returns=returns)       # shared with the lists' own endpoints

@router.get("/overview", response_model=OverviewOut)
def dashboard_overview(request: Request, response: Response, principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
                       now: datetime = Depends(get_now), caches: overview.Caches = Depends(_caches)) -> OverviewOut:
    response.headers.update(NO_STORE)
    found, base = overview.read(session, principal.scope, now, caches), link_base(request)

    def record(r: overview.Record | None) -> OverviewRecord | None:
        if r is None:
            return None
        e, link = r.entry, build_alert_url if r.entry.model == ALERT_MODEL else build_receipt_url
        return OverviewRecord(model=e.model, id=e.id, number=e.number, company=e.company, supplier=to_ref(e.supplier), severity=r.severity, lists=list(r.lists),
                              status=e.status, age_seconds=e.age_seconds, age_from=e.age_from, delay_count=e.delay_count, verified=e.verified,
                              record_url=link(base, e.id))

    return OverviewOut(total=found.total, critical=found.critical, overdue=found.overdue, unverified=found.unverified, action=[record(r) for r in found.action],
                       lists=[OverviewList(key=s.key, severity=s.severity, total=s.total, counted=s.counted, problem=s.problem, first=record(s.first))
                              for s in found.lists], link=link_info(base))
