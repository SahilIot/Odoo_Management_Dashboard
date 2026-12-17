"""Read-only Purchase dashboard endpoints (GET only; there is no write, update or delete route).

Access: Administrator, Management and Purchase department users (``DepartmentScope`` allows PURCHASE). Any other
authenticated user gets 403 and an ``access_denied`` audit row (same policy as every other denial); an
unauthenticated request gets 401. Data comes from the synchronised cache only: this module never contacts Odoo.
Only the ten approved fields are exposed. The "Open in Odoo" link is built on the server from the integer id.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_now, get_session
from app.api.purchase_access import require_purchase_access
from app.api.purchase_intelligence import router as intelligence_router
from app.api.purchase_receipts import router as receipts_router
from app.auth.service import Principal
from app.purchases import service
from app.purchases.cache import OrderCache, get_order_cache
from app.purchases.intelligence import business_today
from app.purchases.links import LINK_NOT_CONFIGURED

router = APIRouter(prefix="/purchases", tags=["purchases"])
router.include_router(intelligence_router)     # /purchases/intelligence/... (cached, read-only analytics)
router.include_router(receipts_router)         # /purchases/receipts/... (delayed goods receipts, cached, read-only)
_NO_STORE = {"Cache-Control": "no-store"}
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 25
StateName = Literal["draft", "sent", "to approve", "purchase", "done", "cancel"]
GroupName = Literal["draft", "pending_approval", "confirmed", "cancelled", "open", "closed"]
AgeName = Literal["within_3", "over_3", "over_7", "over_15"]
ScheduleName = Literal["on_time", "approaching", "passed", "none"]
SortName = Literal["order_date", "expected_date", "number", "supplier", "buyer", "status", "last_updated"]


class Ref(BaseModel):
    id: int
    name: str


class LinkInfo(BaseModel):
    configured: bool
    base: str | None
    message: str | None


class OrderOut(BaseModel):
    id: int
    number: str | None
    supplier: Ref | None
    order_date: str | None
    expected_arrival: str | None
    responsible: Ref | None
    unassigned: bool
    state: str | None
    state_label: str
    group: str
    is_open: bool
    amount_total: str | None
    currency: Ref | None
    last_updated: str | None
    record_url: str | None


class OrderPage(BaseModel):
    items: list[OrderOut]
    total: int
    page: int
    page_size: int
    pages: int
    link: LinkInfo
    truncated: bool = False
    record_limit: int = 0


class CurrencyTotal(BaseModel):
    currency_id: int | None
    currency: str
    confirmed_orders: int
    confirmed_total: str


class SummaryOut(BaseModel):
    total: int
    draft: int
    pending_approval: int
    confirmed: int
    cancelled: int
    other: int
    open: int
    closed: int
    unassigned: int
    confirmed_value_by_currency: list[CurrencyTotal]
    data_as_of: str | None
    link: LinkInfo
    truncated: bool = False
    record_limit: int = 0


SyncState = Literal["never_synced", "running", "success", "partial", "failed", "interrupted"]


class SyncAttempt(BaseModel):
    status: str
    mode: str | None
    started_at: str | None
    finished_at: str | None
    records_seen: int
    error_code: str | None


class SyncSuccess(BaseModel):
    mode: str | None
    started_at: str | None
    finished_at: str | None
    records_seen: int


class SyncStatusOut(BaseModel):
    state: SyncState
    latest_attempt: SyncAttempt | None
    last_success: SyncSuccess | None
    stale_after_seconds: int


class StatusCount(BaseModel):
    state: str | None
    label: str
    group: str
    is_open: bool
    count: int


class OptionsOut(BaseModel):
    suppliers: list[Ref]
    users: list[Ref]


def _link(request: Request) -> LinkInfo:
    base = request.app.state.settings.web_link_base
    return LinkInfo(configured=base is not None, base=base, message=None if base else LINK_NOT_CONFIGURED)


def _base(request: Request) -> str | None:
    return request.app.state.settings.web_link_base


def _iso(value: datetime | None) -> str | None:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ") if value else None


@router.get("/summary", response_model=SummaryOut)
def summary(request: Request, response: Response, principal: Principal = Depends(require_purchase_access),
            session: Session = Depends(get_session), now: datetime = Depends(get_now),
            cache: OrderCache = Depends(get_order_cache)) -> SummaryOut:
    response.headers.update(_NO_STORE)
    snap = cache.get(session, principal.scope, now)
    return SummaryOut(**service.summarize(snap.orders), data_as_of=_iso(snap.as_of), link=_link(request),
                      truncated=snap.truncated, record_limit=service.record_limit())


@router.get("/sync-status", response_model=SyncStatusOut)
def sync_status(response: Response, principal: Principal = Depends(require_purchase_access),
                session: Session = Depends(get_session), now: datetime = Depends(get_now)) -> SyncStatusOut:
    """How the last synchronisation went. Reads ``sync_runs`` only; error messages are never returned."""
    response.headers.update(_NO_STORE)
    return SyncStatusOut(**service.sync_status(session, principal.scope, now))


@router.get("/status-distribution", response_model=list[StatusCount])
def status_distribution(response: Response, principal: Principal = Depends(require_purchase_access),
                        session: Session = Depends(get_session), now: datetime = Depends(get_now),
                        cache: OrderCache = Depends(get_order_cache)) -> list[dict]:
    response.headers.update(_NO_STORE)
    return service.status_distribution(cache.get(session, principal.scope, now).orders)


@router.get("/options", response_model=OptionsOut)
def filter_options(response: Response, principal: Principal = Depends(require_purchase_access),
                   session: Session = Depends(get_session), now: datetime = Depends(get_now),
                   cache: OrderCache = Depends(get_order_cache)) -> dict:
    response.headers.update(_NO_STORE)
    return service.options(cache.get(session, principal.scope, now).orders)


@router.get("", response_model=OrderPage)
def list_orders(request: Request, response: Response,
                search: str | None = Query(None, max_length=64),
                status: StateName | None = None, group: GroupName | None = None,
                supplier_id: int | None = Query(None, ge=1, le=2_147_483_647),
                user_id: int | None = Query(None, ge=1, le=2_147_483_647), unassigned: bool = False,
                date_field: Literal["order", "expected"] = "order",
                date_from: date | None = None, date_to: date | None = None,
                sort: SortName = "order_date", direction: Literal["asc", "desc"] = "desc",
                age: AgeName | None = None, schedule: ScheduleName | None = None,
                page: int = Query(1, ge=1, le=100_000), page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
                principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
                now: datetime = Depends(get_now), cache: OrderCache = Depends(get_order_cache)) -> OrderPage:
    response.headers.update(_NO_STORE)
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=422, detail="date_from must not be after date_to.")
    text = search.strip() if search else None
    filters = service.Filters(search=text or None, status=status, group=group, supplier_id=supplier_id, user_id=user_id,
                              unassigned=unassigned, date_field=date_field, date_from=date_from, date_to=date_to,
                              age=age, schedule=schedule, today=business_today(now))
    snap = cache.get(session, principal.scope, now)
    truncated = snap.truncated
    items, total = service.list_orders(snap.orders, filters, page=page, page_size=page_size, sort=sort, direction=direction)
    base = _base(request)
    return OrderPage(items=[OrderOut(**service.order_out(o, base)) for o in items], total=total, page=page,
                     page_size=page_size, pages=-(-total // page_size), link=_link(request), truncated=truncated,
                     record_limit=service.record_limit())


@router.get("/{order_id}", response_model=OrderOut)
def get_order(request: Request, response: Response, order_id: int = Path(ge=1, le=2_147_483_647),
              principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session)) -> OrderOut:
    response.headers.update(_NO_STORE)
    order = service.load_order(session, principal.scope, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Not found")
    return OrderOut(**service.order_out(order, _base(request)))
