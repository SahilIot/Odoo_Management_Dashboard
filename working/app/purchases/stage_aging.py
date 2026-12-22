
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.roles import Department
from app.auth.scope import DepartmentScope, scoped_incoming_alert_records, scoped_receipt_records
from app.models.sync import SOURCE_TEST, OdooRecord
from app.models.tracking import AlertStageTracking
from app.purchases.receipts import MAX_NAME, _text
from app.sync import alert_tracking, receipt_cache

MIN_STAGE = timedelta(hours=72)          # "3 days or more": exactly 72 hours qualifies
STAGE = "quality.alert.stage"


@dataclass(frozen=True)
class AgingItem:
    id: int
    alert: str | None
    receipt: tuple[int, str] | None
    supplier: tuple[int, str] | None
    purchase: tuple[int, str] | None
    product: tuple[int, str] | None
    stage: str
    stage_entry: datetime
    entry_origin: str
    seconds_in_stage: int


@dataclass(frozen=True)
class AgingPage:
    items: tuple[AgingItem, ...]
    total: int
    as_of: datetime | None


def _ref(value) -> tuple[int, str] | None:
    if (isinstance(value, (list, tuple)) and len(value) == 2 and type(value[0]) is int and value[0] > 0 and isinstance(value[1], str)):
        return value[0], value[1][:MAX_NAME]
    return None


def closing_stage_ids(session: Session, scope: DepartmentScope) -> set[int]:
    """Stages Odoo marks as closing (Solved). An unreadable stage cache means NO stage is known to close, so nothing is hidden by guesswork."""
    stmt = scoped_incoming_alert_records(scope).where(OdooRecord.model == STAGE)
    return {r.odoo_id for r in session.scalars(stmt) if isinstance(r.data, dict) and r.data.get("done") is True}


def _fresh_alert_ids(session: Session, scope: DepartmentScope) -> dict[int, dict]:
    stmt = scoped_incoming_alert_records(scope).where(OdooRecord.model == alert_tracking.ALERT)
    return {r.odoo_id: r.data for r in session.scalars(stmt) if isinstance(r.data, dict)}


def listing(session: Session, scope: DepartmentScope, now: datetime, page: int, page_size: int) -> AgingPage:
    """One page of the qualifying alerts, longest in stage first. Fails closed (empty) without Purchase scope."""
    if not scope.allows(Department.PURCHASE):
        return AgingPage((), 0, None)
    now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
    T = AlertStageTracking
    latest = session.scalar(select(func.max(T.last_observed_at)).where(T.source_environment == SOURCE_TEST))
    if latest is None:
        return AgingPage((), 0, None)
    closing = closing_stage_ids(session, scope)
    where = [T.source_environment == SOURCE_TEST, T.last_observed_at == latest,     # only alerts seen by the newest successful observation
             T.stage_entry_at <= now - MIN_STAGE]
    if closing:
        where.append(T.stage_id.not_in(sorted(closing)))
    total = session.scalar(select(func.count()).select_from(T).where(*where)) or 0
    rows = list(session.scalars(select(T).where(*where).order_by(T.stage_entry_at, T.alert_id).limit(page_size).offset((page - 1) * page_size)))
    alerts = _fresh_alert_ids(session, scope) if rows else {}
    picking_ids = sorted({r[0] for r in (_ref(a.get("picking_id")) for a in alerts.values()) if r})
    pickings = {}
    if rows and picking_ids:
        stmt = scoped_receipt_records(scope).where(OdooRecord.model == receipt_cache.PICKING, OdooRecord.odoo_id.in_(picking_ids))
        pickings = {r.odoo_id: r.data for r in session.scalars(stmt) if isinstance(r.data, dict)}
    items = []
    for r in rows:
        a = alerts.get(r.alert_id, {})
        receipt = _ref(a.get("picking_id"))
        p = pickings.get(receipt[0], {}) if receipt else {}
        items.append(AgingItem(id=r.alert_id, alert=_text(a.get("name")), receipt=receipt, supplier=_ref(p.get("partner_id")),
                               purchase=_ref(p.get("purchase_id")), product=_ref(a.get("product_id")), stage=r.stage_name,
                               stage_entry=r.stage_entry_at, entry_origin=r.entry_origin,
                               seconds_in_stage=max(0, int((now - r.stage_entry_at).total_seconds()))))
    as_of = session.scalar(select(func.max(OdooRecord.last_synced_at)).where(
        OdooRecord.source_environment == SOURCE_TEST, OdooRecord.model == alert_tracking.ALERT))
    return AgingPage(tuple(items), total, as_of)
