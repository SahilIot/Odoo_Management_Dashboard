# Purchase Receipt API router .-> DELAYED ORDERS, BACKORDERS PENDING 48+ HOURS and GR PENDING 3+ DAYS (NEM and NEI).
from __future__ import annotations
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session
from app.api.common import (Company, DEFAULT_PAGE_SIZE, MAX_PAGE, MAX_PAGE_SIZE, NO_STORE, LinkInfo, Ref, link_base, link_info, page_count, to_ref)
from app.api.deps import get_now, get_session
from app.api.purchase_access import require_purchase_access
from app.auth.service import Principal
from app.purchases import backorders, gr_aging, nem_delays
from app.purchases import receipts as rc
from app.purchases.list_cache import ReceiptListCache
from app.purchases.links import build_receipt_url

router = APIRouter(prefix="/receipts", tags=["purchase-receipts"])
class NemItem(BaseModel):
    id: int
    number: str | None
    company: str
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
    company: str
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

class BackorderItem(BaseModel):
    id: int
    number: str | None
    company: str
    original: Ref
    purchase_order: Ref | None
    supplier: Ref | None
    created: str
    pending_seconds: int
    state: str
    state_label: str
    record_url: str | None

class BackorderPage(BaseModel):
    title: str
    min_hours: int
    items: list[BackorderItem]
    total: int
    page: int
    page_size: int
    pages: int
    as_of: str | None
    truncated: bool
    synced: bool                               # false until a successful receipt sync has read the backorder links
    link: LinkInfo

@router.get("/nem-delayed", response_model=NemPage)
def nem_delayed(request: Request, response: Response, page: int = Query(1, ge=1, le=MAX_PAGE),
                page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
                principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
                now: datetime = Depends(get_now), cache: ReceiptListCache = Depends(nem_delays.get_nem_cache),
                company: Company | None = Query(None)) -> NemPage:
    response.headers.update(NO_STORE)
    found = cache.get(session, principal.scope, now)
    listed = [r for r in found.receipts if company in (None, nem_delays.company_of(r.picking_type))]
    base = link_base(request)
    items = [NemItem(id=r.id, number=r.number, company=nem_delays.company_of(r.picking_type), supplier=to_ref(r.supplier), delay_count=r.delay_count, state=r.state,
                     state_label=rc.STATE_LABELS.get(r.state, "Other" if r.state else "No status"),
                     scheduled_date=rc._iso(r.scheduled), purchase_order=to_ref(r.purchase), responsible=to_ref(r.responsible),
                     record_url=build_receipt_url(base, r.id)) for r in nem_delays.page_of(listed, page, page_size)]
    total = len(listed)
    return NemPage(title="PO Receipt - Delayed Orders", min_delay_count=nem_delays.MIN_DELAY_COUNT, items=items, total=total, page=page,
                   page_size=page_size, pages=page_count(total, page_size), as_of=rc._iso(found.as_of), truncated=found.truncated,
                   link=link_info(base))


@router.get("/gr-pending", response_model=GrPage)
def gr_pending(request: Request, response: Response, page: int = Query(1, ge=1, le=MAX_PAGE),
               page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
               principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
               now: datetime = Depends(get_now), cache: ReceiptListCache = Depends(gr_aging.get_gr_cache),
               company: Company | None = Query(None)) -> GrPage:
    response.headers.update(NO_STORE)
    found = gr_aging.listing(cache, session, principal.scope, now, page, page_size, company)
    base = link_base(request)
    items = [GrItem(id=r.id, number=r.number, company=r.company, purchase_order=to_ref(r.purchase), supplier=to_ref(r.supplier), created=rc._iso(r.created),
                    days_pending=gr_aging.age_of(r, now) // timedelta(days=1), state=r.state, state_label=rc.STATE_LABELS.get(r.state, "Other"),
                    source_location=to_ref(r.source), destination_location=to_ref(r.destination), record_url=build_receipt_url(base, r.id))
             for r in found.items]
    return GrPage(title="GR Entries - Pending 3+ Days", min_hours=int(gr_aging.MIN_AGE.total_seconds() // 3600), items=items, total=found.total,
                  page=page, page_size=page_size, pages=page_count(found.total, page_size), as_of=rc._iso(found.as_of), truncated=found.truncated,
                  link=link_info(base))


@router.get("/backorders", response_model=BackorderPage)
def backorders_pending(request: Request, response: Response, page: int = Query(1, ge=1, le=MAX_PAGE),
                       page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
                       principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
                       now: datetime = Depends(get_now), cache: ReceiptListCache = Depends(backorders.get_backorder_cache),
                       company: Company | None = Query(None)) -> BackorderPage:
    response.headers.update(NO_STORE)
    found = backorders.listing(cache, session, principal.scope, now, page, page_size, company)
    base = link_base(request)
    items = [BackorderItem(id=b.id, number=b.number, company=b.company, original=to_ref(b.original), purchase_order=to_ref(b.purchase),
                           supplier=to_ref(b.supplier), created=rc._iso(b.created), pending_seconds=int(backorders.age_of(b, now).total_seconds()),
                           state=b.state, state_label=rc.STATE_LABELS.get(b.state, "Other"), record_url=build_receipt_url(base, b.id)) for b in found.items]
    return BackorderPage(title="PO Receipt - Backorders", min_hours=int(backorders.MIN_AGE.total_seconds() // 3600), items=items, total=found.total,
                         page=page, page_size=page_size, pages=page_count(found.total, page_size), as_of=rc._iso(found.as_of),
                         truncated=found.truncated, synced=found.synced, link=link_info(base))
