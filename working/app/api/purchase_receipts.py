
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_now, get_session
from app.api.purchase_access import require_purchase_access
from app.auth.service import Principal
from app.purchases import gr_aging, nem_delays
from app.purchases import receipts as rc
from app.purchases.links import LINK_NOT_CONFIGURED, build_receipt_url

router = APIRouter(prefix="/receipts", tags=["purchase-receipts"])
_NO_STORE = {"Cache-Control": "no-store"}
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 25


class Ref(BaseModel):
    id: int
    name: str


class LinkInfo(BaseModel):
    configured: bool
    base: str | None
    message: str | None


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


def _base(request: Request) -> str | None:
    return request.app.state.settings.web_link_base


def _link(request: Request) -> LinkInfo:
    base = _base(request)
    return LinkInfo(configured=base is not None, base=base, message=None if base else LINK_NOT_CONFIGURED)


@router.get("/nem-delayed", response_model=NemPage)
def nem_delayed(request: Request, response: Response, page: int = Query(1, ge=1, le=100_000),
                page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
                principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
                now: datetime = Depends(get_now), cache: nem_delays.NemCache = Depends(nem_delays.get_nem_cache)) -> NemPage:
    """PO Receipts NEM receipts whose Odoo Delay Count (stock.picking.delayed_count) is 5 or more, highest first."""
    response.headers.update(_NO_STORE)
    found = cache.get(session, principal.scope, now)
    base = _base(request)
    items = [NemItem(id=r.id, number=r.number, supplier=_ref(r.supplier), delay_count=r.delay_count, state=r.state,
                     state_label=rc.STATE_LABELS.get(r.state, "Other" if r.state else "No status"),
                     scheduled_date=rc._iso(r.scheduled), purchase_order=_ref(r.purchase), responsible=_ref(r.responsible),
                     record_url=build_receipt_url(base, r.id)) for r in nem_delays.page_of(found.receipts, page, page_size)]
    total = len(found.receipts)
    return NemPage(title="PO Receipt NEM - Delayed Orders", min_delay_count=nem_delays.MIN_DELAY_COUNT, items=items, total=total, page=page,
                   page_size=page_size, pages=-(-total // page_size), as_of=rc._iso(found.as_of), truncated=found.truncated,
                   link=_link(request))


@router.get("/gr-pending", response_model=GrPage)
def gr_pending(request: Request, response: Response, page: int = Query(1, ge=1, le=100_000),
               page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
               principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
               now: datetime = Depends(get_now), cache: gr_aging.GrCache = Depends(gr_aging.get_gr_cache)) -> GrPage:
    """GR entries (operation type PO RETURNS (GR) NEM) still Draft, Waiting or Ready that were created 72 hours or more ago, oldest first."""
    response.headers.update(_NO_STORE)
    found = gr_aging.listing(cache, session, principal.scope, now, page, page_size)
    base = _base(request)
    items = [GrItem(id=r.id, number=r.number, purchase_order=_ref(r.purchase), supplier=_ref(r.supplier), created=rc._iso(r.created),
                    days_pending=gr_aging.age_of(r, now) // timedelta(days=1), state=r.state, state_label=rc.STATE_LABELS.get(r.state, "Other"),
                    source_location=_ref(r.source), destination_location=_ref(r.destination), record_url=build_receipt_url(base, r.id))
             for r in found.items]
    return GrPage(title="GR Entries - Pending 3+ Days", min_hours=int(gr_aging.MIN_AGE.total_seconds() // 3600), items=items, total=found.total,
                  page=page, page_size=page_size, pages=-(-found.total // page_size), as_of=rc._iso(found.as_of), truncated=found.truncated,
                  link=_link(request))


def _ref(p) -> Ref | None:
    return Ref(id=p[0], name=p[1]) if p else None
