# Incoming Quality Alert - Stage Aging feature
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta
from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer
from app.models.sync import STATUS_SUCCESS, SyncRun, SyncState
from app.sync.reconcile import not_removed
from app.auth.roles import Department
from app.auth.scope import DepartmentScope, scoped_incoming_alert_records, scoped_receipt_records
from app.models.sync import SOURCE_TEST, OdooRecord
from app.models.tracking import AlertStageTracking
from app.purchases import rules
from app.purchases.receipts import _text
from app.sync import alert_tracking, receipt_cache
from app.sync.approved_fields import QUALITY_COMPANIES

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
    verified: bool
    company: str | None

@dataclass(frozen=True)
class AgingPage:
    items: tuple[AgingItem, ...]
    total: int
    as_of: datetime | None

def closing_stage_ids(session: Session, scope: DepartmentScope) -> set[int]:
    stmt = scoped_incoming_alert_records(scope).where(OdooRecord.model == STAGE)
    return {r.odoo_id for r in session.scalars(stmt) if isinstance(r.data, dict) and r.data.get("done") is True}

def _cached_data(session: Session, scoped, model: str, ids: list[int]) -> dict[int, dict]:
    if not ids:
        return {}
    stmt = scoped.where(OdooRecord.model == model, OdooRecord.odoo_id.in_(ids))
    return {r.odoo_id: r.data for r in session.scalars(stmt) if isinstance(r.data, dict)}

def _successful_syncs():
    return select(SyncRun.started_at, SyncRun.finished_at).where(SyncRun.source_environment == SOURCE_TEST, SyncRun.model == alert_tracking.ALERT,
                                                                 SyncRun.status == STATUS_SUCCESS)

def _next_sync(session: Session, after: datetime) -> datetime | None:
    """When the first successful sync that began after this moment was finished. The run history grows every minute, so only that run is read."""
    row = session.execute(_successful_syncs().where(SyncRun.started_at > after).order_by(SyncRun.started_at, SyncRun.id).limit(1)).first()
    return None if row is None else row[1] or row[0]

def _company(data: dict) -> str | None:
    ref = rules.relation_pair(data.get("company_id"))
    return QUALITY_COMPANIES.get(ref[1]) if ref else None

def _eligible(session: Session, scope: DepartmentScope, now: datetime) -> list[tuple[AlertStageTracking, bool, int]] | None:
    """Every alert of the list as (tracking row, verified, seconds in stage), longest first; None while no alert was ever observed."""
    T = AlertStageTracking
    newest = session.execute(_successful_syncs().order_by(SyncRun.id.desc()).limit(1)).first()
    confirmed_since = newest[0] if newest else session.scalar(select(func.max(T.last_observed_at)).where(T.source_environment == SOURCE_TEST))
    if confirmed_since is None:
        return None
    closing = closing_stage_ids(session, scope)
    where = [T.source_environment == SOURCE_TEST, not_removed(alert_tracking.ALERT, T.alert_id)]
    if closing:
        where.append(T.stage_id.not_in(sorted(closing)))
    next_sync: dict[datetime, datetime | None] = {}
    eligible = []
    for r in session.scalars(select(T).where(*where).order_by(T.stage_entry_at, T.alert_id).options(defer(T.status_json))):
        verified = r.last_observed_at >= confirmed_since
        if verified:
            age = reached = now - r.stage_entry_at
        else:
            age = r.last_observed_at - r.stage_entry_at
            reached = age
            if age < MIN_STAGE:                          # otherwise it is listed already, and the next sync can only add to that
                if r.last_observed_at not in next_sync:
                    next_sync[r.last_observed_at] = _next_sync(session, r.last_observed_at)
                later = next_sync[r.last_observed_at]
                reached = later - r.stage_entry_at if later is not None else age
        if reached >= MIN_STAGE:
            eligible.append((r, verified, max(0, int(age.total_seconds()))))
    return eligible

def listed_ids(session: Session, scope: DepartmentScope, now: datetime) -> tuple[list[int], datetime | None]:
    """The ids of the list and the time of the data: what the overview needs, without reading an alert or its receipt."""
    eligible = _eligible(session, scope, rules.as_utc(now)) if scope.allows(Department.PURCHASE) else None
    return ([], None) if eligible is None else ([r.alert_id for r, _, _ in eligible], as_of(session))

def as_of(session: Session) -> datetime | None:
    """How far the stored alerts are confirmed: the last success of the alerts or of their stages, whichever is older. A poll without changes
    confirms the data too, and a failed run that stored some alerts does not make the rest newer."""
    done = [state.last_success_at if state is not None else None
            for state in (session.get(SyncState, (SOURCE_TEST, model), populate_existing=True) for model in (alert_tracking.ALERT, STAGE))]
    if all(done):
        return min(done)
    return session.scalar(select(func.max(OdooRecord.last_synced_at)).where(
        OdooRecord.source_environment == SOURCE_TEST, OdooRecord.model == alert_tracking.ALERT, OdooRecord.removed_at.is_(None)))

def listing(session: Session, scope: DepartmentScope, now: datetime, page: int, page_size: int,
            company: str | None = None) -> AgingPage:
    if not scope.allows(Department.PURCHASE):
        return AgingPage((), 0, None)
    eligible = _eligible(session, scope, rules.as_utc(now))
    if eligible is None:
        return AgingPage((), 0, None)
    if company is not None:                                  # before counting and paging, so both follow the filter
        ids = [r.alert_id for r, _, _ in eligible]
        matching = set()
        for start in range(0, len(ids), alert_tracking.BATCH):
            found = _cached_data(session, scoped_incoming_alert_records(scope), alert_tracking.ALERT, ids[start:start + alert_tracking.BATCH])
            matching.update(i for i, data in found.items() if _company(data) == company)
        eligible = [e for e in eligible if e[0].alert_id in matching]
    total = len(eligible)
    chosen = eligible[(page - 1) * page_size:page * page_size]
    rows = [r for r, _, _ in chosen]
    alerts = _cached_data(session, scoped_incoming_alert_records(scope), alert_tracking.ALERT, [r.alert_id for r in rows])
    picking_ids = sorted({ref[0] for ref in (rules.relation_pair(a.get("picking_id")) for a in alerts.values()) if ref})
    pickings = _cached_data(session, scoped_receipt_records(scope), receipt_cache.PICKING, picking_ids)
    items = []
    for r, verified, seconds in chosen:
        a = alerts.get(r.alert_id, {})
        receipt = rules.relation_pair(a.get("picking_id"))
        p = pickings.get(receipt[0], {}) if receipt else {}
        items.append(AgingItem(id=r.alert_id, alert=_text(a.get("name")), receipt=receipt, supplier=rules.relation_pair(p.get("partner_id")),
                               purchase=rules.relation_pair(p.get("purchase_id")), product=rules.relation_pair(a.get("product_id")), stage=r.stage_name,
                               stage_entry=r.stage_entry_at, entry_origin=r.entry_origin,
                               seconds_in_stage=seconds, verified=verified, company=_company(a)))
    return AgingPage(tuple(items), total, as_of(session))
