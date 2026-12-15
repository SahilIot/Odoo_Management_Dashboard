"""Read-only access to the cached Purchase Order rows.

The one place the Purchase feature touches the synchronised cache. It queries only through
``scoped_odoo_records`` (department-scoped, TEST source), so a scope without Purchase gets nothing.
No Odoo call, no write.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth.roles import Department
from app.auth.scope import DepartmentScope, scoped_odoo_records
from app.models.sync import OdooRecord

MODEL = "purchase.order"
MAX_ORDERS = 50_000          # same ceiling as the synchroniser


def purchase_rows(session: Session, scope: DepartmentScope) -> list[OdooRecord]:
    """Fail closed: a scope that does not include Purchase gets an empty list, whatever the caller did."""
    if not scope.allows(Department.PURCHASE):
        return []
    stmt = scoped_odoo_records(scope).where(OdooRecord.model == MODEL).order_by(OdooRecord.odoo_id).limit(MAX_ORDERS)
    return list(session.scalars(stmt).all())


def purchase_as_of(session: Session, scope: DepartmentScope) -> datetime | None:
    if not scope.allows(Department.PURCHASE):
        return None
    stmt = scoped_odoo_records(scope).where(OdooRecord.model == MODEL).with_only_columns(func.max(OdooRecord.last_synced_at))
    return session.execute(stmt).scalar()
