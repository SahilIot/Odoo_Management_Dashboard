"""Read-only Delayed Goods Receipts endpoints (GET only). Cached data only; nothing here contacts Odoo.

Access is the same as the rest of Purchase (Administrator, Management, Purchase users; others get 403 and an audit row).
Only incoming receipts whose ACTUAL Odoo Delay Count (stock.picking.delayed_count) is above 5 are served. By default only OPEN receipts
(Ready, Waiting, Waiting Another Operation) are listed and counted; ``view=all`` (or an explicit ``state``) also reaches Done, Cancelled and Draft. The "Open in Odoo" link
is built on the server from the integer record id and the configured Odoo web address.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_now, get_session
from app.api.purchase_access import require_purchase_access
from app.auth.service import Principal
from app.purchases import nem_delays
from app.purchases import receipts as rc
from app.purchases import rules, service
from app.purchases.links import LINK_NOT_CONFIGURED, build_purchase_url, build_receipt_url
from app.purchases.intelligence import BUSINESS_TZ_NAME
from app.purchases.receipts import ReceiptCache, get_receipt_cache
from app.sync import receipt_cache

router = APIRouter(prefix="/receipts", tags=["purchase-receipts"])
_NO_STORE = {"Cache-Control": "no-store"}
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 25
StateName = Literal["open", "draft", "waiting", "confirmed", "assigned", "done", "cancel"]
ViewName = Literal["open", "all"]
LevelName = Literal["delayed", "highly_delayed", "critically_delayed"]
SortName = Literal["delay_count", "scheduled_date", "number", "supplier", "state", "purchase_order", "responsible"]


class Ref(BaseModel):
    id: int
    name: str


class LinkInfo(BaseModel):
    configured: bool
    base: str | None
    message: str | None


class Meta(BaseModel):
    as_of: str | None
    timezone: str
    data_source: str
    delay_count_source: str
    from_cache: bool
    cache_state: str
    sync_state: str
    complete: bool
    incomplete_reasons: list[str]
    truncated: bool
    incoming_receipts_cached: int
    rows_without_usable_delay_count: int
    threshold: int


class ReceiptOut(BaseModel):
    id: int
    number: str | None
    delay_count: int
    alert_level: str
    alert_label: str
    state: str | None
    state_label: str
    is_open: bool
    state_group: str
    scheduled_date: str | None
    date_done: str | None
    created: str | None
    origin: str | None
    picking_type: Ref | None
    supplier: Ref | None
    destination: Ref | None
    responsible: Ref | None
    purchase_order: Ref | None
    record_url: str | None


class ReceiptPage(BaseModel):
    items: list[ReceiptOut]
    total: int
    page: int
    page_size: int
    pages: int
    link: LinkInfo
    meta: Meta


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


class SummaryOut(BaseModel):
    view: str
    state: str | None
    all_groups: dict[str, int]
    total: int
    delayed: int
    highly_delayed: int
    critically_delayed: int
    more_than_10: int
    more_than_15: int
    open: int
    closed: int
    link: LinkInfo
    meta: Meta


class StateOption(BaseModel):
    state: str | None
    label: str
    count: int


class OptionsOut(BaseModel):
    suppliers: list[Ref]
    states: list[StateOption]


class MoveOut(BaseModel):
    id: int
    product: Ref | None
    unit: Ref | None
    ordered: str | None
    received: str | None
    received_status: str
    remaining: str | None
    remaining_is_calculated: bool


class PurchaseOrderOut(BaseModel):
    id: int
    number: str | None
    supplier: Ref | None
    buyer: Ref | None
    state: str | None
    state_label: str
    order_date: str | None
    record_url: str | None


class ReceiptDetail(BaseModel):
    receipt: ReceiptOut
    products: list[MoveOut]
    purchase_order: PurchaseOrderOut | None
    purchase_order_note: str | None
    notes: list[str]
    link: LinkInfo
    meta: Meta


def _base(request: Request) -> str | None:
    return request.app.state.settings.web_link_base


def _link(request: Request) -> LinkInfo:
    base = _base(request)
    return LinkInfo(configured=base is not None, base=base, message=None if base else LINK_NOT_CONFIGURED)


def _meta(snap: rc.ReceiptSnapshot) -> Meta:
    reasons = []
    if snap.sync["state"] != "success":
        reasons.append({"never_synced": "The receipts have never been synchronised.", "running": "A synchronisation is running.",
                        "partial": "The last synchronisation was partial.", "failed": "The last synchronisation failed.",
                        "interrupted": "The last synchronisation did not finish."}.get(snap.sync["state"], "Synchronisation state unknown."))
    if snap.truncated:
        reasons.append("The record limit was reached; some receipts are not included.")
    return Meta(as_of=snap.as_of.strftime("%Y-%m-%dT%H:%M:%SZ") if snap.as_of else None, timezone=BUSINESS_TZ_NAME,
                data_source="Odoo (synchronised cache)", delay_count_source="Odoo field stock.picking.delayed_count (not calculated)",
                from_cache=True, cache_state=snap.cache_state, sync_state=snap.sync["state"], complete=not reasons,
                incomplete_reasons=reasons, truncated=snap.truncated, incoming_receipts_cached=snap.incoming_seen,
                rows_without_usable_delay_count=snap.missing_delay_count, threshold=rc.THRESHOLD_DELAYED)


def _snap(session: Session, principal: Principal, now: datetime, cache: ReceiptCache) -> rc.ReceiptSnapshot:
    return cache.get(session, principal.scope, now)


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


@router.get("/summary", response_model=SummaryOut)
def summary(request: Request, response: Response, view: ViewName = "open", state: StateName | None = None,
            principal: Principal = Depends(require_purchase_access),
            session: Session = Depends(get_session), now: datetime = Depends(get_now),
            cache: ReceiptCache = Depends(get_receipt_cache)) -> SummaryOut:
    response.headers.update(_NO_STORE)
    snap = _snap(session, principal, now, cache)
    return SummaryOut(**rc.summarize(snap.receipts, view, state), link=_link(request), meta=_meta(snap))


@router.get("/options", response_model=OptionsOut)
def filter_options(response: Response, principal: Principal = Depends(require_purchase_access),
                   session: Session = Depends(get_session), now: datetime = Depends(get_now),
                   cache: ReceiptCache = Depends(get_receipt_cache)) -> dict:
    response.headers.update(_NO_STORE)
    return rc.options(_snap(session, principal, now, cache).receipts)


@router.get("", response_model=ReceiptPage)
def list_receipts(request: Request, response: Response,
                  min_delay: int = Query(5, ge=0, le=100), level: LevelName | None = None, state: StateName | None = None,
                  view: ViewName = "open",
                  supplier_id: int | None = Query(None, ge=1, le=2_147_483_647),
                  scheduled_from: date | None = None, scheduled_to: date | None = None,
                  purchase_id: int | None = Query(None, ge=1, le=2_147_483_647),
                  purchase_order: str | None = Query(None, max_length=64), search: str | None = Query(None, max_length=64),
                  sort: SortName = "delay_count", direction: Literal["asc", "desc"] = "desc",
                  page: int = Query(1, ge=1, le=100_000), page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
                  principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
                  now: datetime = Depends(get_now), cache: ReceiptCache = Depends(get_receipt_cache)) -> ReceiptPage:
    response.headers.update(_NO_STORE)
    if min_delay not in rc.MIN_DELAY_CHOICES:
        raise HTTPException(status_code=422, detail="min_delay must be 5, 10 or 15.")
    if scheduled_from and scheduled_to and scheduled_from > scheduled_to:
        raise HTTPException(status_code=422, detail="scheduled_from must not be after scheduled_to.")
    filters = rc.Filters(min_delay=min_delay, level=level, state=state, view=view, supplier_id=supplier_id, scheduled_from=scheduled_from,
                         scheduled_to=scheduled_to, purchase_id=purchase_id,
                         purchase_text=(purchase_order or "").strip() or None, search=(search or "").strip() or None)
    snap = _snap(session, principal, now, cache)
    items, total = rc.list_receipts(snap.receipts, filters, page=page, page_size=page_size, sort=sort, direction=direction)
    base = _base(request)
    return ReceiptPage(items=[ReceiptOut(**rc.receipt_out(r, build_receipt_url(base, r.id))) for r in items], total=total, page=page,
                       page_size=page_size, pages=-(-total // page_size), link=_link(request), meta=_meta(snap))


@router.get("/{receipt_id}", response_model=ReceiptDetail)
def get_receipt(request: Request, response: Response, receipt_id: int = Path(ge=1, le=2_147_483_647),
                principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
                now: datetime = Depends(get_now), cache: ReceiptCache = Depends(get_receipt_cache)) -> ReceiptDetail:
    response.headers.update(_NO_STORE)
    snap = _snap(session, principal, now, cache)
    receipt = next((r for r in snap.receipts if r.id == receipt_id), None)
    if receipt is None:                                   # only receipts above the threshold are served by this feature
        raise HTTPException(status_code=404, detail="Not found")
    base = _base(request)
    order = None
    note = None
    if receipt.purchase is None:
        note = "This receipt has no related purchase order in Odoo."
    else:
        found = service.load_order(session, principal.scope, receipt.purchase[0])
        if found is None:
            note = "The related purchase order is not in the synchronised cache."
        else:
            order = PurchaseOrderOut(id=found.id, number=found.number,
                                     supplier=Ref(id=found.supplier[0], name=found.supplier[1]) if found.supplier else None,
                                     buyer=Ref(id=found.responsible[0], name=found.responsible[1]) if found.responsible else None,
                                     state=found.state, state_label=rules.STATE_LABELS.get(found.state, "Other" if found.state else "No status"),
                                     order_date=found.date_order.strftime("%Y-%m-%dT%H:%M:%SZ") if found.date_order else None,
                                     record_url=build_purchase_url(base, found.id))
    moves = snap.moves.get(receipt.id, ())
    notes = [rc.DELAY_NOTE, rc.QTY_NOTE]
    if not moves:
        notes.append("No products are cached for this receipt.")
    return ReceiptDetail(receipt=ReceiptOut(**rc.receipt_out(receipt, build_receipt_url(base, receipt.id))),
                         products=[MoveOut(**rc.move_out(m, receipt.state)) for m in moves], purchase_order=order, purchase_order_note=note,
                         notes=notes, link=_link(request), meta=_meta(snap))
