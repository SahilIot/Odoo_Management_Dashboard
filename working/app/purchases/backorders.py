# PO Receipts - Backorders pending for 48 hours or more (NEM and NEI).
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta
from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.auth.scope import DepartmentScope, scoped_receipt_records
from app.models.sync import MODE_FULL, SOURCE_TEST, STATUS_SUCCESS, OdooRecord, SyncRun
from app.purchases import rules
from app.purchases.list_cache import ReceiptList, ReceiptListCache, app_cache
from app.purchases.nem_delays import company_of
from app.purchases.receipts import _text
from app.sync import receipt_cache

LINK = "backorder_id"                      # set by the source system on the receipt it creates for the part not yet received
MIN_AGE = timedelta(hours=48)              # "48 hours or longer": exactly 48 hours is included
CLOSED_STATES = ("done", "cancel")

@dataclass(frozen=True)
class Backorder:
    id: int
    number: str | None
    company: str
    original: tuple[int, str]              # the receipt this one was split from; it can itself be a backorder
    purchase: tuple[int, str] | None
    supplier: tuple[int, str] | None
    created: datetime
    state: str

@dataclass(frozen=True)
class BackorderList(ReceiptList):
    synced: bool = True

@dataclass(frozen=True)
class BackorderPage:
    items: tuple
    total: int
    truncated: bool
    as_of: datetime | None
    synced: bool

def to_backorder(row) -> Backorder | None:
    if not rules.valid_record_id(row.odoo_id):
        return None
    d = row.data if isinstance(row.data, dict) else {}
    original, company = rules.relation_pair(d.get(LINK)), company_of(rules.relation_pair(d.get("picking_type_id")))
    state, created = d.get("state"), rules.parse_odoo_datetime(d.get("create_date"))
    if d.get("picking_type_code") != "incoming":
        return None
    if original is None or original[0] == row.odoo_id or company is None or created is None:
        return None
    if not isinstance(state, str) or not state or state in CLOSED_STATES:
        return None
    return Backorder(id=row.odoo_id, number=_text(d.get("name")), company=company, original=original, purchase=rules.relation_pair(d.get("purchase_id")),
                     supplier=rules.relation_pair(d.get("partner_id")), created=created, state=state)

def age_of(b: Backorder, now: datetime) -> timedelta:
    return rules.as_utc(now) - b.created

def links_synced(session: Session, scope: DepartmentScope, field: str = LINK) -> bool:
    run = session.scalar(select(func.max(SyncRun.id)).where(SyncRun.source_environment == SOURCE_TEST, SyncRun.model == receipt_cache.PICKING,
                                                            SyncRun.mode == MODE_FULL, SyncRun.status == STATUS_SUCCESS))
    if run is None:
        return False
    rows = scoped_receipt_records(scope).where(OdooRecord.model == receipt_cache.PICKING)
    sample = session.scalar(rows.where(OdooRecord.last_run_id == run).limit(1)) or session.scalar(rows.order_by(OdooRecord.odoo_id).limit(1))
    return sample is None or field in (sample.data or {})

def load(session: Session, scope: DepartmentScope) -> BackorderList:
    # The database drops rows that can never be listed; ``to_backorder`` still decides.
    rows, cut = receipt_cache.stream_rows(session, scope, receipt_cache.PICKING, receipt_cache.MAX_PICKINGS,
                                          where=(OdooRecord.data["state"].as_string().not_in(CLOSED_STATES),
                                                 OdooRecord.data["picking_type_code"].as_string() == "incoming"))
    return build(rows, cut, session, scope)

def build(rows, cut: bool, session: Session, scope: DepartmentScope) -> BackorderList:
    found = [b for b in (to_backorder(r) for r in rows) if b is not None]
    found.sort(key=lambda b: (b.created, b.id))                                  # oldest first, then by id
    return BackorderList(tuple(found), cut, receipt_cache.receipt_as_of(session, scope), links_synced(session, scope))

def get_backorder_cache(request: Request) -> ReceiptListCache:
    return app_cache(request, "purchase_backorder_cache", load)

def pending(found: ReceiptList, now: datetime, company: str | None = None) -> list[Backorder]:
    return [b for b in found.receipts if age_of(b, now) >= MIN_AGE and company in (None, b.company)]

def listing(cache: ReceiptListCache, session: Session, scope: DepartmentScope, now: datetime, page: int, page_size: int,
            company: str | None = None) -> BackorderPage:
    found = cache.get(session, scope, now)
    eligible = pending(found, now, company)
    start = (page - 1) * page_size
    return BackorderPage(tuple(eligible[start:start + page_size]), len(eligible), found.truncated, found.as_of, getattr(found, "synced", False))