# The open transfers of all six transfer lists in one short read, for the dashboard overview.
# It reads only the fields that decide whether a transfer is listed. Which list a transfer belongs to is decided by each list's own rules.
from __future__ import annotations
from dataclasses import dataclass, field
from fastapi import Request
from sqlalchemy import func
from sqlalchemy.orm import Session
from app.auth.roles import Department
from app.auth.scope import DepartmentScope, scoped_receipt_records
from app.models.sync import OdooRecord
from app.purchases import backorders, dropship, gr_aging, job_work, material_returns, nem_delays
from app.purchases.list_cache import ReceiptList, ReceiptListCache, app_cache
from app.sync import receipt_cache

LISTS = {"nem": nem_delays, "backorder": backorders, "gr": gr_aging, "dropship": dropship, "returns": material_returns, "jobwork": job_work}
FIELDS = ("state", "delayed_count", "picking_type_id", "picking_type_code", "create_date", "scheduled_date", "backorder_id")

@dataclass(frozen=True)
class Transfer:                            # as much of a stored record as the lists' rules look at
    odoo_id: int
    data: dict

@dataclass(frozen=True)
class OpenTransfers(ReceiptList):
    lists: dict[str, ReceiptList] = field(default_factory=dict)

def load(session: Session, scope: DepartmentScope) -> OpenTransfers:
    if not scope.allows(Department.PURCHASE):
        return OpenTransfers((), False, None)
    # Every list leaves finished and cancelled transfers out. A missing status is kept: Material Returns counts those.
    stmt = (scoped_receipt_records(scope).where(OdooRecord.model == receipt_cache.PICKING,
                                                func.coalesce(OdooRecord.data["state"].as_string(), "").not_in(backorders.CLOSED_STATES))
            .with_only_columns(OdooRecord.odoo_id, *(OdooRecord.data[name] for name in FIELDS)).order_by(OdooRecord.odoo_id)
            .limit(receipt_cache.MAX_PICKINGS + 1))
    rows = [Transfer(row[0], dict(zip(FIELDS, row[1:]))) for row in session.execute(stmt)]
    if len(rows) > receipt_cache.MAX_PICKINGS:         # each list has its own limit, so each one is then read on its own
        lists = {key: module.load(session, scope) for key, module in LISTS.items()}
    else:
        lists = {key: module.build(rows, False, session, scope) for key, module in LISTS.items()}
    return OpenTransfers((), False, receipt_cache.receipt_as_of(session, scope), lists)

def get_cache(request: Request) -> ReceiptListCache:
    return app_cache(request, "purchase_open_transfers_cache", load)
