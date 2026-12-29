# PO Receipts - Delayed Orders (NEM and NEI).
from __future__ import annotations
from typing import Sequence
from fastapi import Request
from sqlalchemy.orm import Session
from app.auth.scope import DepartmentScope
from app.models.sync import OdooRecord
from app.purchases.list_cache import ReceiptList, ReceiptListCache, app_cache
from app.purchases.receipts import Receipt, to_receipt
from app.sync import receipt_cache

# The exact operation type name of each company's PO receipts, and the label shown for it.
COMPANY_BY_OPERATION_TYPE = {"PO Receipts NEM": "NEM", "PO Receipts NEI": "NEI"}
REQUIRED_STATE = "assigned"                # Odoo state "assigned" is shown as Ready; every other state is excluded
MIN_DELAY_COUNT = 5                        # "5 or greater": a count of exactly 5 is included

def company_of(picking_type: tuple[int, str] | None) -> str | None:
    if picking_type is None:
        return None
    return COMPANY_BY_OPERATION_TYPE.get(picking_type[1].rsplit(": ", 1)[-1].strip())

def is_listed(r: Receipt) -> bool:
    return r.delay_count >= MIN_DELAY_COUNT and r.state == REQUIRED_STATE and company_of(r.picking_type) is not None

def load(session: Session, scope: DepartmentScope) -> ReceiptList:
    # The database drops rows that can never be listed; ``is_listed`` below still decides.
    rows, cut = receipt_cache.stream_rows(session, scope, receipt_cache.PICKING, receipt_cache.MAX_PICKINGS,
                                          where=(OdooRecord.data["state"].as_string() == REQUIRED_STATE,
                                                 OdooRecord.data["picking_type_code"].as_string() == "incoming"))
    return build(rows, cut, session, scope)

def build(rows, cut: bool, session: Session, scope: DepartmentScope) -> ReceiptList:
    found = [rc for rc in (to_receipt(r) for r in rows) if rc is not None and is_listed(rc)]
    found.sort(key=lambda r: (-r.delay_count, r.id))
    return ReceiptList(tuple(found), cut, receipt_cache.receipt_as_of(session, scope))

def get_nem_cache(request: Request) -> ReceiptListCache:
    return app_cache(request, "purchase_nem_cache", load)

def page_of(items: Sequence[Receipt], page: int, page_size: int) -> list[Receipt]:
    start = (page - 1) * page_size
    return list(items[start:start + page_size])