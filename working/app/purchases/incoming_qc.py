"""Incoming QC NEM - Ready receipts with the dashboard-observed time in Ready.

Lists every cached receipt of the operation type "Incoming QC NEM" that is Ready (state 'assigned') right now, longest observed Ready first,
and flags those the dashboard has continuously observed in Ready for 48 hours or more. The Ready time comes ONLY from the dashboard's own
tracking table (``picking_ready_tracking``, written after successful synchronisations); no Odoo date is used as a substitute. Read-only,
cache only.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.auth.roles import Department
from app.auth.scope import DepartmentScope, scoped_receipt_records
from app.models.sync import SOURCE_TEST, OdooRecord
from app.models.tracking import READY_STATE, PickingReadyTracking
from app.purchases import rules
from app.purchases.receipts import MAX_NAME, _text
from app.sync import receipt_cache
from app.sync.approved_fields import TRACKED_OPERATION_TYPE

MIN_READY = timedelta(hours=48)          # "48 hours or more": exactly 48 hours qualifies
MAX_PRODUCTS_SHOWN = 3


@dataclass(frozen=True)
class IncomingItem:
    id: int
    number: str | None
    origin: str | None
    supplier: tuple[int, str] | None
    purchase: tuple[int, str] | None
    products: tuple[str, ...]
    product_count: int
    ready_since: datetime
    observed_seconds: int
    ready_origin: str
    reached_48h: bool
    scheduled: datetime | None


@dataclass(frozen=True)
class IncomingPage:
    items: tuple[IncomingItem, ...]
    total: int
    reached_total: int
    as_of: datetime | None


def _ref(value) -> tuple[int, str] | None:
    if (isinstance(value, (list, tuple)) and len(value) == 2 and type(value[0]) is int and value[0] > 0 and isinstance(value[1], str)):
        return value[0], value[1][:MAX_NAME]
    return None


def _products(session: Session, scope: DepartmentScope, ids: list[int]) -> dict[int, list[str]]:
    """Product names per receipt from the cached stock.move rows (each name once, in move order)."""
    out: dict[int, list[str]] = {i: [] for i in ids}
    if not ids:
        return out
    picking = OdooRecord.data["picking_id"][0].as_integer()
    stmt = (scoped_receipt_records(scope).where(OdooRecord.model == receipt_cache.MOVE, picking.in_(ids)).order_by(OdooRecord.odoo_id))
    for row in session.scalars(stmt):
        data = row.data if isinstance(row.data, dict) else {}
        pid, product = _ref(data.get("picking_id")), _ref(data.get("product_id"))
        if pid is not None and product is not None and pid[0] in out and product[1] not in out[pid[0]]:
            out[pid[0]].append(product[1])
    return out


def listing(session: Session, scope: DepartmentScope, now: datetime, page: int, page_size: int) -> IncomingPage:
    """One page of the qualifying receipts. Fails closed (empty) without Purchase scope. Filtering and sorting happen in the database."""
    if not scope.allows(Department.PURCHASE):
        return IncomingPage((), 0, 0, None)
    now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
    T = PickingReadyTracking
    where = (T.source_environment == SOURCE_TEST, T.last_state == READY_STATE, T.ready_since.is_not(None),
             or_(T.operation_type == TRACKED_OPERATION_TYPE, T.operation_type.like("%: " + TRACKED_OPERATION_TYPE)))
    total = session.scalar(select(func.count()).select_from(T).where(*where)) or 0
    reached = session.scalar(select(func.count()).select_from(T).where(*where, T.ready_since <= now - MIN_READY)) or 0
    rows = list(session.scalars(select(T).where(*where).order_by(T.ready_since, T.picking_id).limit(page_size).offset((page - 1) * page_size)))
    ids = [r.picking_id for r in rows]
    cached = {}
    if ids:
        stmt = scoped_receipt_records(scope).where(OdooRecord.model == receipt_cache.PICKING, OdooRecord.odoo_id.in_(ids))
        cached = {r.odoo_id: r.data for r in session.scalars(stmt) if isinstance(r.data, dict)}
    products = _products(session, scope, ids)
    items = []
    for r in rows:
        d = cached.get(r.picking_id, {})
        names = products.get(r.picking_id, [])
        items.append(IncomingItem(
            id=r.picking_id, number=_text(d.get("name")), origin=_text(d.get("origin")), supplier=_ref(d.get("partner_id")),
            purchase=_ref(d.get("purchase_id")), products=tuple(names[:MAX_PRODUCTS_SHOWN]), product_count=len(names),
            ready_since=r.ready_since, observed_seconds=max(0, int((now - r.ready_since).total_seconds())), ready_origin=r.ready_origin or "", reached_48h=now - r.ready_since >= MIN_READY,
            scheduled=rules.parse_odoo_datetime(d.get("scheduled_date"))))
    return IncomingPage(tuple(items), total, reached, receipt_cache.receipt_as_of(session, scope))
