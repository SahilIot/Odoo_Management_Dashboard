"""Read-only PO Receipt NEM - Delayed Orders endpoint (GET only). Cached data only; nothing here contacts Odoo.

Access is the same as the rest of Purchase (Administrator, Management, Purchase users; others get 403 and an audit row).
Only Ready (``assigned``) receipts of the operation type "PO Receipts NEM" whose ACTUAL Odoo Delay Count (stock.picking.delayed_count) is 5 or more
are served, highest first. The "Open in Odoo" link is built on the server from the integer record id and the configured Odoo web address.
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_now, get_session
from app.api.purchase_access import require_purchase_access
from app.auth.service import Principal
from app.purchases import nem_delays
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


def _ref(p) -> Ref | None:
    return Ref(id=p[0], name=p[1]) if p else None
