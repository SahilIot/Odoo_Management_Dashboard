# Overdue RFQs: purchase orders that stay in the status RFQ or RFQ Sent for 72 hours or more. Read-only, from the synchronised data only.
from __future__ import annotations
from datetime import datetime, timedelta
from typing import Literal
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session
from app.api.common import (Company, DEFAULT_PAGE_SIZE, MAX_PAGE, MAX_PAGE_SIZE, NO_STORE, LinkInfo, Ref, link_base, link_info, page_count, to_ref)
from app.api.deps import get_now, get_session
from app.api.purchase_access import require_purchase_access
from app.auth.service import Principal
from app.purchases import overdue_rfqs, rules
from app.purchases.links import build_purchase_url
from app.purchases.receipts import _iso

router = APIRouter(prefix="/orders", tags=["purchase-orders"])
MAX_ID = 2_147_483_647

class RfqItem(BaseModel):
    id: int
    number: str | None
    vendor: Ref | None
    company: str
    state: Literal["draft", "sent"]
    state_label: str
    created: str
    age_days: int
    age_seconds: int
    overdue_seconds: int                       # the time beyond the first 72 hours
    record_url: str | None

class RfqVendor(BaseModel):
    id: int
    name: str
    total: int

class RfqFigures(BaseModel):
    draft: int
    sent: int
    nem: int
    nei: int
    other: int                                 # of a company that is neither
    oldest_seconds: int | None
    undated: int                               # open RFQs without a readable creation time: in no list and no total

class RfqPage(BaseModel):
    title: str
    min_hours: int
    items: list[RfqItem]
    total: int
    page: int
    page_size: int
    pages: int
    as_of: str | None
    truncated: bool
    synced: bool                               # false until the open RFQs have been read once
    figures: RfqFigures                        # of the records that match the filters
    vendors: list[RfqVendor]                   # the vendors to choose from: every one with an overdue RFQ in the chosen company and status
    link: LinkInfo

def figures_of(t: overdue_rfqs.RfqTotals, undated: int) -> RfqFigures:
    return RfqFigures(draft=t.draft, sent=t.sent, nem=t.nem, nei=t.nei, other=t.other, oldest_seconds=t.oldest_seconds, undated=undated)

@router.get("/overdue-rfqs", response_model=RfqPage)
def overdue(request: Request, response: Response, page: int = Query(1, ge=1, le=MAX_PAGE), page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
            principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session), now: datetime = Depends(get_now),
            company: Company | None = Query(None), state: Literal["draft", "sent"] | None = Query(None),
            vendor: int | None = Query(None, ge=1, le=MAX_ID)) -> RfqPage:
    response.headers.update(NO_STORE)
    found = overdue_rfqs.listing(session, principal.scope, now, page, page_size, company=company, state=state, vendor=vendor)
    base, items = link_base(request), []
    for r in found.items:
        age = overdue_rfqs.age_of(r, now)
        items.append(RfqItem(id=r.id, number=r.number, vendor=to_ref(r.vendor), company=r.company, state=r.state, state_label=rules.STATE_LABELS[r.state], created=_iso(r.created),
                             age_days=age // timedelta(days=1), age_seconds=int(age.total_seconds()), overdue_seconds=int((age - overdue_rfqs.MIN_AGE).total_seconds()),
                             record_url=build_purchase_url(base, r.id)))
    return RfqPage(title="Overdue RFQs", min_hours=int(overdue_rfqs.MIN_AGE.total_seconds() // 3600), items=items, total=found.total, page=page, page_size=page_size,
                   pages=page_count(found.total, page_size), as_of=_iso(found.found.as_of), truncated=found.found.truncated, synced=found.found.synced,
                   figures=figures_of(found.totals, found.found.undated), vendors=[RfqVendor(id=i, name=n, total=c) for i, n, c in found.vendors], link=link_info(base))
