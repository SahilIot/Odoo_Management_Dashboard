# INcoming Quality Control module.
# Two features : 1 Ready receipts listing and 2 Stage aging listing.
from __future__ import annotations
from datetime import datetime
from typing import Literal
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session
from app.api.common import (Company, DEFAULT_PAGE_SIZE, MAX_PAGE, MAX_PAGE_SIZE, NO_STORE, LinkInfo, Ref, link_base, link_info, page_count, to_ref)
from app.api.deps import get_now, get_session
from app.api.purchase_access import require_purchase_access
from app.auth.service import Principal
from app.purchases import incoming_qc, stage_aging
from app.sync import alert_coverage
from app.purchases.links import build_alert_url, build_receipt_url
from app.purchases.receipts import _iso

router = APIRouter(prefix="/incoming-qc-nem", tags=["inventory"])
class IncomingItem(BaseModel):
    id: int
    number: str | None
    company: str
    origin: str | None
    supplier: Ref | None
    purchase_order: Ref | None
    products: list[str]
    product_count: int
    ready_since: str | None          # null unless verified from the source history
    observed_seconds: int | None
    ready_origin: str
    reached_48h: bool
    scheduled_date: str | None
    waiting_since: str | None
    record_url: str | None

class IncomingPage(BaseModel):
    title: str
    min_hours: int
    items: list[IncomingItem]
    total: int
    reached_total: int               # verified, Ready for more than 48 hours
    unverified_total: int            # Ready, without a verifiable Waiting -> Ready time
    page: int
    page_size: int
    pages: int
    as_of: str | None
    link: LinkInfo

@router.get("/ready", response_model=IncomingPage)
def incoming_ready(request: Request, response: Response, page: int = Query(1, ge=1, le=MAX_PAGE),
                   page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
                   principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
                   now: datetime = Depends(get_now), company: Company | None = Query(None),
                   history: Literal["verified", "unverified"] = Query("verified")) -> IncomingPage:
    response.headers.update(NO_STORE)
    found = incoming_qc.listing(session, principal.scope, now, page, page_size, company, history)
    base = link_base(request)
    items = [IncomingItem(id=i.id, number=i.number, company=i.company, waiting_since=_iso(i.waiting_since), origin=i.origin, supplier=to_ref(i.supplier), purchase_order=to_ref(i.purchase),
                          products=list(i.products), product_count=i.product_count, ready_since=_iso(i.ready_since),
                          observed_seconds=i.observed_seconds, ready_origin=i.ready_origin, reached_48h=i.reached_48h, scheduled_date=_iso(i.scheduled), record_url=build_receipt_url(base, i.id))
             for i in found.items]
    return IncomingPage(title="Incoming QC - Ready receipts", min_hours=int(incoming_qc.MIN_READY.total_seconds() // 3600),
                        items=items, total=found.total, reached_total=found.reached_total, unverified_total=found.unverified_total, page=page, page_size=page_size, pages=page_count(found.total, page_size),
                        as_of=_iso(found.as_of), link=link_info(base))


class AgingItem(BaseModel):
    id: int
    alert: str | None
    company: str | None
    receipt: Ref | None
    supplier: Ref | None
    purchase_order: Ref | None
    product: Ref | None
    stage: str
    stage_entry: str
    entry_origin: str
    seconds_in_stage: int
    days_in_stage: int
    verified: bool
    record_url: str | None


class AlertSync(BaseModel):
    company: str
    synced: Literal["yes", "no", "unknown"]    # has a successful sync ever covered this company
    last_failed: bool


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
    sync: list[AlertSync]


@router.get("/stage-aging", response_model=AgingPage)
def incoming_stage_aging(request: Request, response: Response, page: int = Query(1, ge=1, le=MAX_PAGE),
                         page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
                         principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
                         now: datetime = Depends(get_now), company: Company | None = Query(None)) -> AgingPage:
    response.headers.update(NO_STORE)
    found = stage_aging.listing(session, principal.scope, now, page, page_size, company)
    base = link_base(request)
    items = [AgingItem(id=i.id, alert=i.alert, company=i.company, receipt=to_ref(i.receipt), supplier=to_ref(i.supplier), purchase_order=to_ref(i.purchase),
                       product=to_ref(i.product), stage=i.stage, stage_entry=_iso(i.stage_entry), entry_origin=i.entry_origin,
                       seconds_in_stage=i.seconds_in_stage, days_in_stage=i.seconds_in_stage // 86_400, verified=i.verified, record_url=build_alert_url(base, i.id))
             for i in found.items]
    return AgingPage(title="Incoming Quality Alert - Stage Aging", min_hours=int(stage_aging.MIN_STAGE.total_seconds() // 3600), items=items,
                     total=found.total, page=page, page_size=page_size, pages=page_count(found.total, page_size), as_of=_iso(found.as_of),
                     link=link_info(base), sync=[AlertSync(company=c.company, synced=c.synced, last_failed=c.last_failed)
                                                for c in alert_coverage.statuses(session)])
