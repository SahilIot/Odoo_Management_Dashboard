
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.roles import Department
from app.auth.scope import DepartmentScope, scoped_incoming_alert_records, scoped_receipt_records
from app.models.sync import SOURCE_TEST, OdooRecord
from app.models.tracking import AlertStageTracking
from app.purchases import rules
from app.purchases.receipts import _text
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


def closing_stage_ids(session: Session, scope: DepartmentScope) -> set[int]:
    """Stages Odoo marks as closing (Solved). An unreadable stage cache means NO stage is known to close, so nothing is hidden by guesswork."""
    stmt = scoped_incoming_alert_records(scope).where(OdooRecord.model == STAGE)
    return {r.odoo_id for r in session.scalars(stmt) if isinstance(r.data, dict) and r.data.get("done") is True}


def _cached_data(session: Session, scoped, model: str, ids: list[int]) -> dict[int, dict]:
    """``{Odoo id: stored data}`` for just these rows of one cached model."""
    if not ids:
        return {}
    stmt = scoped.where(OdooRecord.model == model, OdooRecord.odoo_id.in_(ids))
    return {r.odoo_id: r.data for r in session.scalars(stmt) if isinstance(r.data, dict)}


def listing(session: Session, scope: DepartmentScope, now: datetime, page: int, page_size: int) -> AgingPage:
    """One page of the qualifying alerts, longest in stage first. Fails closed (empty) without Purchase scope."""
    if not scope.allows(Department.PURCHASE):
        return AgingPage((), 0, None)
    now = rules.as_utc(now)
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
    alerts = _cached_data(session, scoped_incoming_alert_records(scope), alert_tracking.ALERT, [r.alert_id for r in rows])
    picking_ids = sorted({ref[0] for ref in (rules.relation_pair(a.get("picking_id")) for a in alerts.values()) if ref})
    pickings = _cached_data(session, scoped_receipt_records(scope), receipt_cache.PICKING, picking_ids)
    items = []
    for r in rows:
        a = alerts.get(r.alert_id, {})
        receipt = rules.relation_pair(a.get("picking_id"))
        p = pickings.get(receipt[0], {}) if receipt else {}
        items.append(AgingItem(id=r.alert_id, alert=_text(a.get("name")), receipt=receipt, supplier=rules.relation_pair(p.get("partner_id")),
                               purchase=rules.relation_pair(p.get("purchase_id")), product=rules.relation_pair(a.get("product_id")), stage=r.stage_name,
                               stage_entry=r.stage_entry_at, entry_origin=r.entry_origin,
                               seconds_in_stage=max(0, int((now - r.stage_entry_at).total_seconds()))))
    as_of = session.scalar(select(func.max(OdooRecord.last_synced_at)).where(
        OdooRecord.source_environment == SOURCE_TEST, OdooRecord.model == alert_tracking.ALERT))
    return AgingPage(tuple(items), total, as_of)
