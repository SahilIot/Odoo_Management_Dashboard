"""Read-only access to the cached goods-receipt rows (stock.picking and stock.move).

Mirrors ``purchase_cache``: every query goes through ``scoped_receipt_records`` (PURCHASE department, TEST source), so a scope
without Purchase gets nothing. No Odoo call, no write. Rows are streamed in batches so a large cache never sits in memory twice.
"""
from __future__ import annotations

from datetime import datetime
from typing import Iterator

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.roles import Department
from app.auth.scope import DepartmentScope, scoped_receipt_records
from app.models.sync import SOURCE_TEST, STATUS_SUCCESS, OdooRecord, SyncRun

PICKING, MOVE = "stock.picking", "stock.move"
MAX_PICKINGS = 100_000
MAX_MOVES = 300_000
BATCH = 2000


def stream_rows(session: Session, scope: DepartmentScope, model: str, limit: int) -> tuple[list[OdooRecord], bool]:
    """Up to ``limit`` rows of one receipt model (ordered by Odoo id) and whether MORE exist. Fail closed without Purchase."""
    if model not in (PICKING, MOVE) or not scope.allows(Department.PURCHASE):
        return [], False
    stmt = (scoped_receipt_records(scope).where(OdooRecord.model == model).order_by(OdooRecord.odoo_id)
            .limit(limit + 1).execution_options(yield_per=BATCH))
    rows: list[OdooRecord] = []
    for row in session.scalars(stmt):
        rows.append(row)
        if len(rows) > limit:
            break
    return rows[:limit], len(rows) > limit


def iter_rows(session: Session, scope: DepartmentScope, model: str, limit: int) -> Iterator[OdooRecord]:
    rows, _ = stream_rows(session, scope, model, limit)
    yield from rows


def receipt_row_by_id(session: Session, scope: DepartmentScope, odoo_id: int) -> OdooRecord | None:
    if not scope.allows(Department.PURCHASE) or isinstance(odoo_id, bool) or not isinstance(odoo_id, int) or odoo_id < 1:
        return None
    stmt = scoped_receipt_records(scope).where(OdooRecord.model == PICKING, OdooRecord.odoo_id == odoo_id).limit(1)
    return session.scalars(stmt).first()


def receipt_as_of(session: Session, scope: DepartmentScope) -> datetime | None:
    if not scope.allows(Department.PURCHASE):
        return None
    stmt = scoped_receipt_records(scope).where(OdooRecord.model == PICKING).with_only_columns(func.max(OdooRecord.last_synced_at))
    return session.execute(stmt).scalar()


def receipt_sync_runs(session: Session, scope: DepartmentScope) -> tuple[SyncRun | None, SyncRun | None]:
    """(latest attempt, latest success) of the receipt sync (stock.picking). Fail closed: no Purchase access gives (None, None)."""
    if not scope.allows(Department.PURCHASE):
        return None, None
    base = select(SyncRun).where(SyncRun.source_environment == SOURCE_TEST, SyncRun.model == PICKING)
    order = (SyncRun.started_at.desc(), SyncRun.id.desc())
    latest = session.scalars(base.order_by(*order).limit(1)).first()
    success = session.scalars(base.where(SyncRun.status == STATUS_SUCCESS).order_by(*order).limit(1)).first()
    return latest, success


def receipt_fingerprint(session: Session, scope: DepartmentScope) -> tuple | None:
    """A cheap signature of the cached receipt rows (aggregates only; no row data is loaded)."""
    if not scope.allows(Department.PURCHASE):
        return None
    out = []
    for model in (PICKING, MOVE):
        stmt = scoped_receipt_records(scope).where(OdooRecord.model == model).with_only_columns(
            func.count(OdooRecord.id), func.coalesce(func.sum(OdooRecord.odoo_id), 0), func.max(OdooRecord.last_synced_at),
            func.max(OdooRecord.odoo_write_date), func.max(OdooRecord.last_run_id))
        count, id_sum, synced, written, run = session.execute(stmt).one()
        out.append((int(count or 0), int(id_sum or 0), None if synced is None else str(synced), written, run))
    return tuple(out)
