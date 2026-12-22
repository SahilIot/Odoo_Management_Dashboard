
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.common import (DEFAULT_PAGE_SIZE, MAX_PAGE, MAX_PAGE_SIZE, NO_STORE, LinkInfo, Ref, link_base, link_info, page_count, to_ref)
from app.api.deps import get_now, get_session
from app.api.purchase_access import require_purchase_access
from app.auth.service import Principal
from app.purchases import gr_aging, nem_delays
from app.purchases import receipts as rc
from app.purchases.list_cache import ReceiptListCache
from app.purchases.links import build_receipt_url

router = APIRouter(prefix="/receipts", tags=["purchase-receipts"])
class NemItem(BaseModel):
    id: int
    number: str | None
    supplier: Ref | None
    delay_count: int
    state: str | None
    state_label: str
    scheduled_date: str | None
    purchase_order: Ref | None
    responsible: Ref | None
    record_url: str | None


class GrItem(BaseModel):
    id: int
    number: str | None
    purchase_order: Ref | None
    supplier: Ref | None
    created: str
    days_pending: int
    state: str
    state_label: str
    source_location: Ref | None
    destination_location: Ref | None
    record_url: str | None


class GrPage(BaseModel):
    title: str
    min_hours: int
    items: list[GrItem]
    total: int
    page: int
    page_size: int
    pages: int
    as_of: str | None
    truncated: bool
    link: LinkInfo


class NemPage(BaseModel):
    title: str
    min_delay_count: int
    items: list[NemItem]
    total: int
    page: int
    page_size: int
    pages: int
    as_of: str | None
    truncated: bool
    link: LinkInfo


@router.get("/nem-delayed", response_model=NemPage)
def nem_delayed(request: Request, response: Response, page: int = Query(1, ge=1, le=MAX_PAGE),
                page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
                principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
                now: datetime = Depends(get_now), cache: ReceiptListCache = Depends(nem_delays.get_nem_cache)) -> NemPage:
    """PO Receipts NEM receipts whose Odoo Delay Count (stock.picking.delayed_count) is 5 or more, highest first."""
    response.headers.update(NO_STORE)
    found = cache.get(session, principal.scope, now)
    base = link_base(request)
    items = [NemItem(id=r.id, number=r.number, supplier=to_ref(r.supplier), delay_count=r.delay_count, state=r.state,
                     state_label=rc.STATE_LABELS.get(r.state, "Other" if r.state else "No status"),
                     scheduled_date=rc._iso(r.scheduled), purchase_order=to_ref(r.purchase), responsible=to_ref(r.responsible),
                     record_url=build_receipt_url(base, r.id)) for r in nem_delays.page_of(found.receipts, page, page_size)]
    total = len(found.receipts)
    return NemPage(title="PO Receipt NEM - Delayed Orders", min_delay_count=nem_delays.MIN_DELAY_COUNT, items=items, total=total, page=page,
                   page_size=page_size, pages=page_count(total, page_size), as_of=rc._iso(found.as_of), truncated=found.truncated,
                   link=link_info(base))


@router.get("/gr-pending", response_model=GrPage)
def gr_pending(request: Request, response: Response, page: int = Query(1, ge=1, le=MAX_PAGE),
               page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
               principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
               now: datetime = Depends(get_now), cache: ReceiptListCache = Depends(gr_aging.get_gr_cache)) -> GrPage:
    """GR entries (operation type PO RETURNS (GR) NEM) still Draft, Waiting or Ready that were created 72 hours or more ago, oldest first."""
    response.headers.update(NO_STORE)
    found = gr_aging.listing(cache, session, principal.scope, now, page, page_size)
    base = link_base(request)
    items = [GrItem(id=r.id, number=r.number, purchase_order=to_ref(r.purchase), supplier=to_ref(r.supplier), created=rc._iso(r.created),
                    days_pending=gr_aging.age_of(r, now) // timedelta(days=1), state=r.state, state_label=rc.STATE_LABELS.get(r.state, "Other"),
                    source_location=to_ref(r.source), destination_location=to_ref(r.destination), record_url=build_receipt_url(base, r.id))
             for r in found.items]
    return GrPage(title="GR Entries - Pending 3+ Days", min_hours=int(gr_aging.MIN_AGE.total_seconds() // 3600), items=items, total=found.total,
                  page=page, page_size=page_size, pages=page_count(found.total, page_size), as_of=rc._iso(found.as_of), truncated=found.truncated,
                  link=link_info(base))
