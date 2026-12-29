# Incoming QC Nem - Ready Receipts.
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from app.sync.reconcile import not_removed
from app.auth.roles import Department
from app.auth.scope import DepartmentScope, scoped_receipt_records
from app.models.sync import SOURCE_TEST, OdooRecord
from app.models.tracking import ORIGIN_BASELINE, ORIGIN_SOURCE_HISTORY, ORIGIN_TRANSITION, READY_STATE, WAITING_STATES, PickingReadyTracking
from app.purchases import rules
from app.purchases.receipts import _text
from app.sync import receipt_cache
from app.sync.approved_fields import TRACKED_OPERATION_COMPANIES

MIN_READY = timedelta(hours=48)          # "more than 48 hours": exactly 48 hours does not qualify
MAX_PRODUCTS_SHOWN = 3
# Two separate views. VERIFIED: the source history shows Waiting -> Ready and its time, more than 48 hours ago.
# UNVERIFIED: every other Ready receipt. Its real Ready time is unknown, so it gets no time and no duration.
VERIFIED, UNVERIFIED = "verified", "unverified"

@dataclass(frozen=True)
class IncomingItem:
    id: int
    number: str | None
    origin: str | None
    supplier: tuple[int, str] | None
    purchase: tuple[int, str] | None
    products: tuple[str, ...]
    product_count: int
    ready_since: datetime | None
    observed_seconds: int | None
    ready_origin: str
    reached_48h: bool
    scheduled: datetime | None
    waiting_since: datetime | None
    company: str

@dataclass(frozen=True)
class IncomingPage:
    items: tuple[IncomingItem, ...]
    total: int
    reached_total: int
    as_of: datetime | None
    unverified_total: int = 0

def _products(session: Session, scope: DepartmentScope, ids: list[int]) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {i: [] for i in ids}
    if not ids:
        return out
    picking = OdooRecord.data["picking_id"][0].as_integer()
    stmt = (scoped_receipt_records(scope).where(OdooRecord.model == receipt_cache.MOVE, picking.in_(ids)).order_by(OdooRecord.odoo_id))
    for row in session.scalars(stmt):
        data = row.data if isinstance(row.data, dict) else {}
        pid, product = rules.relation_pair(data.get("picking_id")), rules.relation_pair(data.get("product_id"))
        if pid is not None and product is not None and pid[0] in out and product[1] not in out[pid[0]]:
            out[pid[0]].append(product[1])
    return out

def _views(now: datetime, company: str | None = None) -> dict[str, tuple]:
    T = PickingReadyTracking
    names = [name for name, code in TRACKED_OPERATION_COMPANIES.items() if company in (None, code)]
    ready = (T.source_environment == SOURCE_TEST, T.last_state == READY_STATE, T.ready_since.is_not(None),
             or_(*(c for name in names for c in (T.operation_type == name, T.operation_type.like("%: " + name)))),
             not_removed(receipt_cache.PICKING, T.picking_id))
    return {VERIFIED: ready + (T.ready_origin == ORIGIN_SOURCE_HISTORY, T.ready_from_state.in_(WAITING_STATES),
                               T.ready_since < now - MIN_READY),
            UNVERIFIED: ready + (T.ready_origin.in_((ORIGIN_BASELINE, ORIGIN_TRANSITION)),)}

def listed_ids(session: Session, scope: DepartmentScope, now: datetime) -> tuple[list[int], int, datetime | None]:
    """The ids of the verified list, the number of unverified receipts and the time of the data: what the overview needs, without reading any receipt."""
    if not scope.allows(Department.PURCHASE):
        return [], 0, None
    T, views = PickingReadyTracking, _views(rules.as_utc(now))
    return (list(session.scalars(select(T.picking_id).where(*views[VERIFIED]))),
            session.scalar(select(func.count()).select_from(T).where(*views[UNVERIFIED])) or 0, receipt_cache.receipt_as_of(session, scope))

def listing(session: Session, scope: DepartmentScope, now: datetime, page: int, page_size: int,
            company: str | None = None, history: str = VERIFIED) -> IncomingPage:
    if not scope.allows(Department.PURCHASE):
        return IncomingPage((), 0, 0, None)
    now = rules.as_utc(now)
    T, views = PickingReadyTracking, _views(now, company)
    totals = {key: session.scalar(select(func.count()).select_from(T).where(*where)) or 0 for key, where in views.items()}
    order = (T.ready_since, T.picking_id) if history == VERIFIED else (T.picking_id,)
    rows = list(session.scalars(select(T).where(*views[history]).order_by(*order).limit(page_size).offset((page - 1) * page_size)))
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
        since = r.ready_since if r.ready_origin == ORIGIN_SOURCE_HISTORY else None
        items.append(IncomingItem(
            id=r.picking_id, number=_text(d.get("name")), origin=_text(d.get("origin")), supplier=rules.relation_pair(d.get("partner_id")),
            purchase=rules.relation_pair(d.get("purchase_id")), products=tuple(names[:MAX_PRODUCTS_SHOWN]), product_count=len(names),
            ready_since=since, observed_seconds=None if since is None else max(0, int((now - since).total_seconds())),
            ready_origin=r.ready_origin or "", reached_48h=since is not None and now - since > MIN_READY,
            scheduled=rules.parse_odoo_datetime(d.get("scheduled_date")), waiting_since=r.waiting_since,
            company=TRACKED_OPERATION_COMPANIES[r.operation_type.rsplit(": ", 1)[-1]]))
    return IncomingPage(tuple(items), totals[history], totals[VERIFIED], receipt_cache.receipt_as_of(session, scope), totals[UNVERIFIED])