"""Read-only access to the cached goods-receipt rows (stock.picking and stock.move).

Every query goes through ``scoped_receipt_records`` (PURCHASE department, TEST source), so a scope
without Purchase gets nothing. No Odoo call, no write. Rows are streamed in batches so a large cache never sits in memory twice.
"""
from __future__ import annotations

from datetime import datetime
from typing import Sequence

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth.roles import Department
from app.auth.scope import DepartmentScope, scoped_receipt_records
from app.models.sync import OdooRecord

PICKING, MOVE = "stock.picking", "stock.move"
MAX_PICKINGS = 100_000
BATCH = 2000


def stream_rows(session: Session, scope: DepartmentScope, model: str, limit: int, where: Sequence = ()) -> tuple[list[OdooRecord], bool]:
    """Up to ``limit`` rows of one receipt model that match ``where`` (ordered by Odoo id) and whether MORE match. Fail closed without
    Purchase. ``where`` only narrows the scoped query; it can never widen it."""
    if model not in (PICKING, MOVE) or not scope.allows(Department.PURCHASE):
        return [], False
    stmt = (scoped_receipt_records(scope).where(OdooRecord.model == model, *where).order_by(OdooRecord.odoo_id)
            .limit(limit + 1).execution_options(yield_per=BATCH))
    rows: list[OdooRecord] = []
    for row in session.scalars(stmt):
        rows.append(row)
        if len(rows) > limit:
            break
    return rows[:limit], len(rows) > limit


def receipt_as_of(session: Session, scope: DepartmentScope) -> datetime | None:
    if not scope.allows(Department.PURCHASE):
        return None
    stmt = scoped_receipt_records(scope).where(OdooRecord.model == PICKING).with_only_columns(func.max(OdooRecord.last_synced_at))
    return session.execute(stmt).scalar()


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
