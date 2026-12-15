"""Read-only access to the cached Purchase Order rows.

The one place the Purchase feature touches the synchronised cache. It queries only through
``scoped_odoo_records`` (department-scoped, TEST source), so a scope without Purchase gets nothing.
No Odoo call, no write.
"""
from __future__ import annotations

import inspect
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.roles import Department
from app.auth.scope import DepartmentScope, scoped_odoo_records
from app.models.sync import SOURCE_TEST, STATUS_SUCCESS, OdooRecord, SyncRun
from app.sync.service import SyncService

MODEL = "purchase.order"
MAX_ORDERS = 50_000          # same ceiling as the synchroniser


def _service_stale_after() -> timedelta:
    """The sync service's own ``stale_after`` default, read from its signature so the value is kept in one place only."""
    default = inspect.signature(SyncService.__init__).parameters["stale_after"].default
    if not isinstance(default, timedelta):
        raise RuntimeError("The sync service no longer declares a stale_after default.")
    return default


STALE_AFTER = _service_stale_after()     # a "running" row older than this is treated as abandoned (the service reaps it too)


def purchase_rows(session: Session, scope: DepartmentScope) -> list[OdooRecord]:
    """Fail closed: a scope that does not include Purchase gets an empty list, whatever the caller did."""
    if not scope.allows(Department.PURCHASE):
        return []
    stmt = scoped_odoo_records(scope).where(OdooRecord.model == MODEL).order_by(OdooRecord.odoo_id).limit(MAX_ORDERS)
    return list(session.scalars(stmt).all())


def purchase_rows_flagged(session: Session, scope: DepartmentScope) -> tuple[list[OdooRecord], bool]:
    """Like ``purchase_rows`` but also says whether the cache holds MORE than MAX_ORDERS rows.

    It reads MAX_ORDERS + 1 rows (same order); the extra row only proves there is more data and is never returned.
    Returns ``(at most MAX_ORDERS rows, truncated)``. Fail closed: no Purchase access gives ``([], False)``.
    """
    if not scope.allows(Department.PURCHASE):
        return [], False
    stmt = scoped_odoo_records(scope).where(OdooRecord.model == MODEL).order_by(OdooRecord.odoo_id).limit(MAX_ORDERS + 1)
    rows = list(session.scalars(stmt).all())
    return rows[:MAX_ORDERS], len(rows) > MAX_ORDERS


def purchase_row_by_id(session: Session, scope: DepartmentScope, odoo_id: int) -> OdooRecord | None:
    """One cached order by its Odoo id: a department-scoped query on the unique (source, model, id) key.

    The scope restriction is part of the SQL (never fetch first and check afterwards). No Purchase access, or a
    value that is not a plain positive integer, gives None without touching the database.
    """
    if not scope.allows(Department.PURCHASE) or isinstance(odoo_id, bool) or not isinstance(odoo_id, int) or odoo_id < 1:
        return None
    stmt = scoped_odoo_records(scope).where(OdooRecord.model == MODEL, OdooRecord.odoo_id == odoo_id).limit(1)
    return session.scalars(stmt).first()


def purchase_as_of(session: Session, scope: DepartmentScope) -> datetime | None:
    if not scope.allows(Department.PURCHASE):
        return None
    stmt = scoped_odoo_records(scope).where(OdooRecord.model == MODEL).with_only_columns(func.max(OdooRecord.last_synced_at))
    return session.execute(stmt).scalar()


def purchase_sync_runs(session: Session, scope: DepartmentScope) -> tuple[SyncRun | None, SyncRun | None]:
    """(latest attempt, latest successful run) of the Purchase Order sync. Read-only; each is one LIMIT 1 query.

    The latest attempt is ordered by ``started_at DESC, id DESC`` and may be failed, partial or still running, so the
    latest success is looked up on its own. Fail closed: no Purchase access gives ``(None, None)``.
    """
    if not scope.allows(Department.PURCHASE):
        return None, None
    base = select(SyncRun).where(SyncRun.source_environment == SOURCE_TEST, SyncRun.model == MODEL)
    order = (SyncRun.started_at.desc(), SyncRun.id.desc())
    latest = session.scalars(base.order_by(*order).limit(1)).first()
    success = session.scalars(base.where(SyncRun.status == STATUS_SUCCESS).order_by(*order).limit(1)).first()
    return latest, success


def purchase_fingerprint(session: Session, scope: DepartmentScope) -> tuple | None:
    """A cheap signature of the cached Purchase rows (one aggregate query, no row data is loaded).

    Changes whenever rows are added, removed or re-synchronised: row count, the sum of external ids, the newest
    ``last_synced_at``, the newest Odoo write date and the newest sync run id. Fail closed: no Purchase access gives None.
    """
    if not scope.allows(Department.PURCHASE):
        return None
    stmt = scoped_odoo_records(scope).where(OdooRecord.model == MODEL).with_only_columns(
        func.count(OdooRecord.id), func.coalesce(func.sum(OdooRecord.odoo_id), 0), func.max(OdooRecord.last_synced_at),
        func.max(OdooRecord.odoo_write_date), func.max(OdooRecord.last_run_id))
    count, id_sum, synced, written, run = session.execute(stmt).one()
    return (int(count or 0), int(id_sum or 0), None if synced is None else str(synced), written, run)
