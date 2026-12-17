"""Read-only Purchase Intelligence endpoints (GET only). Cached data only; nothing here contacts Odoo.

Access is the same as the rest of Purchase (Administrator, Management, Purchase users; others get 403 and an audit row).
Every response carries ``meta``: when the data was last synchronised (``as_of``), the business time zone, whether the
numbers come from the cache, whether the data is incomplete (record limit reached, sync not successful) and whether
an older cache entry was served because the database could not be read (``cache.stale``). ``provenance`` names the origin
of every returned figure: Odoo source, Calculated, Estimated or Unavailable.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_now, get_session
from app.api.purchase_access import require_purchase_access
from app.auth.service import Principal
from app.purchases import attention as attention_ix
from app.purchases import intelligence as ix
from app.purchases.cache import TTL, OrderCache, Snapshot, get_order_cache
from app.purchases.links import build_purchase_url

router = APIRouter(prefix="/intelligence", tags=["purchase-intelligence"])
_NO_STORE = {"Cache-Control": "no-store"}
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 25
Source = Literal["Odoo source", "Calculated", "Estimated", "Unavailable"]
RuleName = Literal["expected_date_passed", "approval_over_7_days", "rfq_over_14_days", "missing_buyer", "missing_expected_date"]


class Ref(BaseModel):
    id: int
    name: str


class CacheInfo(BaseModel):
    state: Literal["fresh", "hit", "stale"]
    stale: bool
    stale_reason: str | None
    loaded_at: str | None
    age_seconds: int
    max_age_seconds: int


class Meta(BaseModel):
    as_of: str | None
    timezone: str
    business_today: str
    data_source: str
    from_cache: bool
    cache: CacheInfo
    sync_state: str
    complete: bool
    incomplete_reasons: list[str]
    truncated: bool
    record_limit: int


class Unavailable(BaseModel):
    item: str
    reason: str


class Ageing(BaseModel):
    bucket: str
    min_days: int
    max_days: int | None
    count: int


class MoneyRow(BaseModel):
    currency_id: int | None
    currency: str
    orders: int
    total: str
    orders_without_amount: int


class StateCount(BaseModel):
    state: str | None
    label: str
    group: str
    is_open: bool
    count: int


class Unassigned(BaseModel):
    all: int
    open: int


class MissingDate(BaseModel):
    all: int
    open: int
    confirmed_open: int


class PassedSummary(BaseModel):
    label: str
    count: int
    max_days: int
    note: str
    receipt_status: Source


class CurrencyTotals(BaseModel):
    currency_id: int | None
    currency: str
    confirmed_orders: int
    confirmed_total: str
    confirmed_orders_without_amount: int
    open_confirmed_orders: int
    open_confirmed_total: str
    open_confirmed_orders_without_amount: int
    expected_date_passed_orders: int
    expected_date_passed_total: str
    expected_date_passed_orders_without_amount: int


class OverviewOut(BaseModel):
    meta: Meta
    provenance: dict[str, str]
    unavailable: list[Unavailable]
    total: int
    by_state: list[StateCount]
    open: int
    open_confirmed: int
    unassigned_buyer: Unassigned
    missing_expected_date: MissingDate
    expected_date_passed: PassedSummary
    ageing: list[Ageing]
    currency_totals: list[CurrencyTotals]


class OrderFacts(BaseModel):
    id: int
    number: str | None
    supplier: Ref | None
    buyer: Ref | None
    state: str | None
    state_label: str
    order_date: str | None
    expected_arrival: str | None
    expected_date: str | None
    amount_total: str | None
    currency: Ref | None
    last_updated: str | None
    record_url: str | None


class LateItem(OrderFacts):
    days_elapsed: int
    label: str
    receipt_status: Source


class LateOut(BaseModel):
    meta: Meta
    provenance: dict[str, str]
    unavailable: list[Unavailable]
    label: str
    note: str
    total: int
    page: int
    page_size: int
    pages: int
    max_days: int
    items: list[LateItem]
    ageing: list[Ageing]
    currency_totals: list[MoneyRow]


class SupplierRow(BaseModel):
    rank: int
    supplier: Ref | None
    open_orders: int
    confirmed_open_orders: int
    draft_orders: int
    pending_approval_orders: int
    expected_date_passed_orders: int
    currency_totals: list[MoneyRow]


class SuppliersOut(BaseModel):
    meta: Meta
    provenance: dict[str, str]
    unavailable: list[Unavailable]
    open_orders: int
    total_suppliers: int
    total_groups: int
    open_orders_without_supplier: int
    page: int
    page_size: int
    pages: int
    items: list[SupplierRow]


class Reason(BaseModel):
    rule: RuleName
    basis: Source
    days: int | None
    text: str


class Contact(BaseModel):
    buyer: Ref | None
    buyer_note: str | None
    supplier: Ref | None
    supplier_contact: Source


class FollowUpItem(OrderFacts):
    reasons: list[Reason]
    who_to_contact: Contact


class Thresholds(BaseModel):
    approval_days: int
    rfq_days: int


class FollowUpOut(BaseModel):
    meta: Meta
    provenance: dict[str, str]
    unavailable: list[Unavailable]
    total: int
    page: int
    page_size: int
    pages: int
    rule_counts: dict[str, int]
    not_assessable: dict[str, int]
    thresholds: Thresholds
    age_note: str
    items: list[FollowUpItem]


class FollowUpPerson(BaseModel):
    buyer: Ref | None
    buyer_note: str | None
    orders: int
    rule_counts: dict[str, int]
    oldest_days: int | None
    suppliers: int
    contact_details: Source


class FollowUpPeopleOut(BaseModel):
    meta: Meta
    provenance: dict[str, str]
    unavailable: list[Unavailable]
    total: int
    orders_needing_follow_up: int
    page: int
    page_size: int
    pages: int
    thresholds: Thresholds
    age_note: str
    items: list[FollowUpPerson]


class AgeBucket(BaseModel):
    bucket: str
    min_days: int
    max_days: int | None
    count: int
    over_threshold: bool


class AgeGroup(BaseModel):
    total: int
    over_threshold: int
    threshold_days: int
    not_assessable: int
    future_dated: int
    oldest_days: int | None
    ageing: list[AgeBucket]


class AttentionOut(BaseModel):
    meta: Meta
    provenance: dict[str, str]
    unavailable: list[Unavailable]
    basis: Source
    age_note: str
    approval: AgeGroup
    rfq: AgeGroup


def _meta(snap: Snapshot, today: date) -> Meta:
    reasons: list[str] = []
    if snap.truncated:
        reasons.append("record_limit_reached")
    if snap.stale:
        reasons.append("stale_cache_database_unavailable")
    state = snap.sync.get("state", "never_synced")
    if state != "success":
        reasons.append(f"sync_{state}")
    return Meta(as_of=snap.as_of.strftime("%Y-%m-%dT%H:%M:%SZ") if snap.as_of else None, timezone=ix.BUSINESS_TZ_NAME,
                business_today=today.isoformat(), data_source=ix.DATA_SOURCE_TEXT, from_cache=True,
                cache=CacheInfo(state=snap.cache_state, stale=snap.stale, stale_reason=snap.stale_reason,
                                loaded_at=snap.loaded_at.strftime("%Y-%m-%dT%H:%M:%SZ") if snap.loaded_at else None,
                                age_seconds=snap.age_seconds, max_age_seconds=int(TTL.total_seconds())),
                sync_state=state, complete=not reasons, incomplete_reasons=reasons, truncated=snap.truncated,
                record_limit=snap.record_limit)


def _common(snap: Snapshot, now: datetime, provenance: dict) -> dict:
    today = ix.business_today(now)
    return {"meta": _meta(snap, today), "provenance": provenance, "unavailable": list(ix.UNAVAILABLE_INFORMATION)}, today


def _snapshot(session: Session, principal: Principal, now: datetime, cache: OrderCache) -> Snapshot:
    return cache.get(session, principal.scope, now, allow_stale=True)


def _url(request: Request):
    base = request.app.state.settings.web_link_base
    return lambda record_id: build_purchase_url(base, record_id)


@router.get("/overview", response_model=OverviewOut)
def overview(response: Response, principal: Principal = Depends(require_purchase_access),
             session: Session = Depends(get_session), now: datetime = Depends(get_now),
             cache: OrderCache = Depends(get_order_cache)) -> dict:
    response.headers.update(_NO_STORE)
    snap = _snapshot(session, principal, now, cache)
    common, today = _common(snap, now, ix.OVERVIEW_PROVENANCE)
    return {**common, **ix.overview(snap.orders, today)}


@router.get("/late", response_model=LateOut)
def late(request: Request, response: Response, supplier_id: int | None = Query(None, ge=1, le=2_147_483_647),
         user_id: int | None = Query(None, ge=1, le=2_147_483_647), unassigned: bool = False,
         min_days: int = Query(1, ge=1, le=100_000), page: int = Query(1, ge=1, le=100_000),
         page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
         principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
         now: datetime = Depends(get_now), cache: OrderCache = Depends(get_order_cache)) -> dict:
    response.headers.update(_NO_STORE)
    snap = _snapshot(session, principal, now, cache)
    common, today = _common(snap, now, {**ix.ORDER_FIELD_SOURCES, "ageing": ix.SRC_CALC, "currency_totals": ix.SRC_CALC,
                                        "total": ix.SRC_CALC, "max_days": ix.SRC_CALC})
    data = ix.late(snap.orders, today, ix.OrderFilter(supplier_id, user_id, unassigned), min_days=min_days, page=page,
                   page_size=page_size, url_for=_url(request))
    return {**common, **data, "page": page, "page_size": page_size, "pages": -(-data["total"] // page_size)}


@router.get("/suppliers", response_model=SuppliersOut)
def suppliers(response: Response, page: int = Query(1, ge=1, le=100_000),
              page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
              principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
              now: datetime = Depends(get_now), cache: OrderCache = Depends(get_order_cache)) -> dict:
    response.headers.update(_NO_STORE)
    snap = _snapshot(session, principal, now, cache)
    common, today = _common(snap, now, {"supplier": ix.SRC_ODOO, "open_orders": ix.SRC_CALC, "currency_totals": ix.SRC_CALC,
                                        "expected_date_passed_orders": ix.SRC_CALC, "rank": ix.SRC_CALC,
                                        "supplier_contact": ix.SRC_NA})
    data = ix.suppliers(snap.orders, today, page=page, page_size=page_size)
    return {**common, **data, "page": page, "page_size": page_size, "pages": -(-data["total_groups"] // page_size)}


@router.get("/follow-up", response_model=FollowUpOut)
def follow_up(request: Request, response: Response, rule: RuleName | None = None,
              supplier_id: int | None = Query(None, ge=1, le=2_147_483_647),
              user_id: int | None = Query(None, ge=1, le=2_147_483_647), unassigned: bool = False,
              page: int = Query(1, ge=1, le=100_000), page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
              principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
              now: datetime = Depends(get_now), cache: OrderCache = Depends(get_order_cache)) -> dict:
    response.headers.update(_NO_STORE)
    snap = _snapshot(session, principal, now, cache)
    common, today = _common(snap, now, {**ix.ORDER_FIELD_SOURCES, "reasons": "Calculated or Estimated (see each reason's basis)",
                                        "who_to_contact": "Odoo source (names only)", "supplier_contact": ix.SRC_NA})
    data = ix.follow_up(snap.orders, today, ix.OrderFilter(supplier_id, user_id, unassigned), rule=rule, page=page,
                        page_size=page_size, url_for=_url(request))
    return {**common, **data, "page": page, "page_size": page_size, "pages": -(-data["total"] // page_size)}


@router.get("/follow-up/people", response_model=FollowUpPeopleOut)
def follow_up_people(response: Response, page: int = Query(1, ge=1, le=100_000),
                     page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
                     principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session),
                     now: datetime = Depends(get_now), cache: OrderCache = Depends(get_order_cache)) -> dict:
    response.headers.update(_NO_STORE)
    snap = _snapshot(session, principal, now, cache)
    common, today = _common(snap, now, {"buyer": "Odoo source (names only)", "orders": "Calculated", "rule_counts": "Calculated or Estimated",
                                        "oldest_days": "Calculated or Estimated", "contact_details": ix.SRC_NA})
    data = ix.follow_up_people(snap.orders, today, page=page, page_size=page_size)
    return {**common, **data, "page": page, "page_size": page_size, "pages": -(-data["total"] // page_size),
            "thresholds": {"approval_days": ix.APPROVAL_AGE_DAYS, "rfq_days": ix.RFQ_AGE_DAYS}, "age_note": ix.AGE_ESTIMATE_NOTE}


@router.get("/attention", response_model=AttentionOut)
def attention(response: Response, principal: Principal = Depends(require_purchase_access),
              session: Session = Depends(get_session), now: datetime = Depends(get_now),
              cache: OrderCache = Depends(get_order_cache)) -> dict:
    """Estimated ageing of orders awaiting approval and of RFQ / RFQ Sent orders (from date_order). Cached data only."""
    response.headers.update(_NO_STORE)
    snap = _snapshot(session, principal, now, cache)
    common, today = _common(snap, now, {"approval": ix.SRC_EST, "rfq": ix.SRC_EST, "ageing": ix.SRC_EST, "over_threshold": ix.SRC_EST,
                                        "not_assessable": ix.SRC_CALC, "future_dated": ix.SRC_CALC, "oldest_days": ix.SRC_EST})
    return {**common, **attention_ix.attention(snap.orders, today), "basis": ix.SRC_EST}
