
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.common import (DEFAULT_PAGE_SIZE, MAX_PAGE, MAX_PAGE_SIZE, NO_STORE, LinkInfo, Ref, link_base, link_info, page_count, to_ref)
from app.api.deps import get_now, get_session
from app.api.purchase_access import require_purchase_access
from app.auth.service import Principal
from app.purchases import incoming_qc, stage_aging
from app.purchases.links import build_alert_url, build_receipt_url
from app.purchases.receipts import _iso

router = APIRouter(prefix="/incoming-qc-nem", tags=["inventory"])
class IncomingItem(BaseModel):
    id: int
    number: str | None
    origin: str | None
    supplier: Ref | None
    purchase_order: Ref | None
    products: list[str]
    product_count: int
    ready_since: str
    observed_seconds: int
    ready_origin: str
    reached_48h: bool
    scheduled_date: str | None
    record_url: str | None


class IncomingPage(BaseModel):
    title: str
    min_hours: int
    items: list[IncomingItem]
    total: int
    reached_total: int
    page: int
    page_size: int
    pages: int
    as_of: str | None
    link: LinkInfo


@router.get("/ready", response_model=IncomingPage)
def incoming_ready(request: Request, response: Response, page: int = Query(1, ge=1, le=MAX_PAGE),
                   page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
                   principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
                   now: datetime = Depends(get_now)) -> IncomingPage:
    """Every Incoming QC NEM receipt that is Ready now, longest observed Ready first, each flagged when observed Ready for 48 hours or more."""
    response.headers.update(NO_STORE)
    found = incoming_qc.listing(session, principal.scope, now, page, page_size)
    base = link_base(request)
    items = [IncomingItem(id=i.id, number=i.number, origin=i.origin, supplier=to_ref(i.supplier), purchase_order=to_ref(i.purchase),
                          products=list(i.products), product_count=i.product_count, ready_since=_iso(i.ready_since),
                          observed_seconds=i.observed_seconds, ready_origin=i.ready_origin, reached_48h=i.reached_48h, scheduled_date=_iso(i.scheduled), record_url=build_receipt_url(base, i.id))
             for i in found.items]
    return IncomingPage(title="Incoming QC NEM - Ready receipts", min_hours=int(incoming_qc.MIN_READY.total_seconds() // 3600),
                        items=items, total=found.total, reached_total=found.reached_total, page=page, page_size=page_size, pages=page_count(found.total, page_size),
                        as_of=_iso(found.as_of), link=link_info(base))


class AgingItem(BaseModel):
    id: int
    alert: str | None
    receipt: Ref | None
    supplier: Ref | None
    purchase_order: Ref | None
    product: Ref | None
    stage: str
    stage_entry: str
    entry_origin: str
    seconds_in_stage: int
    days_in_stage: int
    record_url: str | None


class AgingPage(BaseModel):
    title: str
    min_hours: int
    items: list[AgingItem]
    total: int
    page: int
    page_size: int
    pages: int
    as_of: str | None
    link: LinkInfo


@router.get("/stage-aging", response_model=AgingPage)
def incoming_stage_aging(request: Request, response: Response, page: int = Query(1, ge=1, le=MAX_PAGE),
                         page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
                         principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
                         now: datetime = Depends(get_now)) -> AgingPage:
    """Incoming QC NEM quality alerts that have stayed in their CURRENT stage for 72 hours or more, longest first."""
    response.headers.update(NO_STORE)
    found = stage_aging.listing(session, principal.scope, now, page, page_size)
    base = link_base(request)
    items = [AgingItem(id=i.id, alert=i.alert, receipt=to_ref(i.receipt), supplier=to_ref(i.supplier), purchase_order=to_ref(i.purchase),
                       product=to_ref(i.product), stage=i.stage, stage_entry=_iso(i.stage_entry), entry_origin=i.entry_origin,
                       seconds_in_stage=i.seconds_in_stage, days_in_stage=i.seconds_in_stage // 86_400, record_url=build_alert_url(base, i.id))
             for i in found.items]
    return AgingPage(title="Incoming Quality Alert - Stage Aging", min_hours=int(stage_aging.MIN_STAGE.total_seconds() // 3600), items=items,
                     total=found.total, page=page, page_size=page_size, pages=page_count(found.total, page_size), as_of=_iso(found.as_of),
                     link=link_info(base))
