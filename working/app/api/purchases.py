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

from app.api.deps import deny, get_now, get_principal, get_session
from app.auth.roles import Department
from app.auth.service import Principal
from app.purchases import rules, service
from app.purchases.links import LINK_NOT_CONFIGURED

router = APIRouter(prefix="/purchases", tags=["purchases"])
_NO_STORE = {"Cache-Control": "no-store"}
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 25
StateName = Literal["draft", "sent", "to approve", "purchase", "done", "cancel"]
GroupName = Literal["draft", "pending_approval", "confirmed", "cancelled", "open", "closed"]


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


class StatusCount(BaseModel):
    state: str | None
    label: str
    group: str
    is_open: bool
    count: int


class OptionsOut(BaseModel):
    suppliers: list[Ref]
    users: list[Ref]


def require_purchase_access(principal: Principal = Depends(get_principal), session: Session = Depends(get_session),
                            now: datetime = Depends(get_now)) -> Principal:
    if not principal.scope.allows(Department.PURCHASE):
        raise deny(session, principal, now, "department_scope", department=Department.PURCHASE.value)
    return principal


def _link(request: Request) -> LinkInfo:
    base = request.app.state.settings.web_link_base
    return LinkInfo(configured=base is not None, base=base, message=None if base else LINK_NOT_CONFIGURED)


def _base(request: Request) -> str | None:
    return request.app.state.settings.web_link_base


def _iso(value: datetime | None) -> str | None:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ") if value else None


@router.get("/summary", response_model=SummaryOut)
def summary(request: Request, response: Response, principal: Principal = Depends(require_purchase_access),
            session: Session = Depends(get_session)) -> SummaryOut:
    response.headers.update(_NO_STORE)
    data = service.summarize(service.load_orders(session, principal.scope))
    return SummaryOut(**data, data_as_of=_iso(service.data_as_of(session, principal.scope)), link=_link(request))


@router.get("/status-distribution", response_model=list[StatusCount])
def status_distribution(response: Response, principal: Principal = Depends(require_purchase_access),
                        session: Session = Depends(get_session)) -> list[dict]:
    response.headers.update(_NO_STORE)
    return service.status_distribution(service.load_orders(session, principal.scope))


@router.get("/options", response_model=OptionsOut)
def filter_options(response: Response, principal: Principal = Depends(require_purchase_access),
                   session: Session = Depends(get_session)) -> dict:
    response.headers.update(_NO_STORE)
    return service.options(service.load_orders(session, principal.scope))


@router.get("", response_model=OrderPage)
def list_orders(request: Request, response: Response,
                search: str | None = Query(None, max_length=64),
                status: StateName | None = None, group: GroupName | None = None,
                supplier_id: int | None = Query(None, ge=1, le=2_147_483_647),
                user_id: int | None = Query(None, ge=1, le=2_147_483_647), unassigned: bool = False,
                date_field: Literal["order", "expected"] = "order",
                date_from: date | None = None, date_to: date | None = None,
                page: int = Query(1, ge=1, le=100_000), page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
                principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session)) -> OrderPage:
    response.headers.update(_NO_STORE)
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=422, detail="date_from must not be after date_to.")
    text = search.strip() if search else None
    filters = service.Filters(search=text or None, status=status, group=group, supplier_id=supplier_id, user_id=user_id,
                              unassigned=unassigned, date_field=date_field, date_from=date_from, date_to=date_to)
    items, total = service.list_orders(service.load_orders(session, principal.scope), filters, page=page, page_size=page_size)
    base = _base(request)
    return OrderPage(items=[OrderOut(**service.order_out(o, base)) for o in items], total=total, page=page,
                     page_size=page_size, pages=-(-total // page_size), link=_link(request))


@router.get("/{order_id}", response_model=OrderOut)
def get_order(request: Request, response: Response, order_id: int = Path(ge=1, le=2_147_483_647),
              principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session)) -> OrderOut:
    response.headers.update(_NO_STORE)
    for order in service.load_orders(session, principal.scope):
        if order.id == order_id:
            return OrderOut(**service.order_out(order, _base(request)))
    raise HTTPException(status_code=404, detail="Not found")
