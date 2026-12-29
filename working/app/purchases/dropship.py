# NEI Dropship - open orders 24 hours or more past their Scheduled Date.
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta
from fastapi import Request
from sqlalchemy.orm import Session
from app.auth.roles import Department
from app.auth.scope import DepartmentScope
from app.models.sync import STATUS_SUCCESS, OdooRecord
from app.purchases import rules
from app.purchases.backorders import CLOSED_STATES, links_synced
from app.purchases.incoming_qc import _products
from app.purchases.list_cache import ReceiptList, ReceiptListCache, app_cache
from app.purchases.receipts import _text
from app.sync import receipt_cache, status
from app.sync.approved_fields import NEI_DROPSHIP_TYPE

COMPANY = "NEI"                            # the operation type belongs to this company; NEM has a separate type, which is not read
TYPE_CODE = "dropship"
MIN_OVERDUE = timedelta(hours=24)          # "24 hours or more": exactly 24 hours is included
SYNC_FIELD = "sale_id"                     # read from the same version on as the dropship orders, so its presence shows they were read

@dataclass(frozen=True)
class Dropship:
    id: int
    number: str | None
    purchase: tuple[int, str] | None
    sale: tuple[int, str] | None
    supplier: tuple[int, str] | None
    scheduled: datetime | None
    state: str

@dataclass(frozen=True)
class DropshipList(ReceiptList):
    synced: bool = True

@dataclass(frozen=True)
class DropshipPage:
    items: tuple[Dropship, ...]
    products: dict[int, list[str]]
    total: int
    oldest_seconds: int | None
    undated: int                           # open orders without a readable Scheduled Date: never called delayed, only counted
    truncated: bool
    as_of: datetime | None
    synced: bool
    last_failed: bool

def is_nei_dropship(picking_type: tuple[int, str] | None, code: object) -> bool:
    return code == TYPE_CODE and picking_type is not None and picking_type[1].rsplit(": ", 1)[-1].strip() == NEI_DROPSHIP_TYPE

def to_dropship(row) -> Dropship | None:
    if not rules.valid_record_id(row.odoo_id):
        return None
    d = row.data if isinstance(row.data, dict) else {}
    state = d.get("state")
    if not is_nei_dropship(rules.relation_pair(d.get("picking_type_id")), d.get("picking_type_code")):
        return None
    if not isinstance(state, str) or not state or state in CLOSED_STATES:
        return None
    return Dropship(id=row.odoo_id, number=_text(d.get("name")), purchase=rules.relation_pair(d.get("purchase_id")), sale=rules.relation_pair(d.get("sale_id")),
                    supplier=rules.relation_pair(d.get("partner_id")), scheduled=rules.parse_odoo_datetime(d.get("scheduled_date")), state=state)

def overdue_by(o: Dropship, now: datetime) -> timedelta:
    return rules.as_utc(now) - o.scheduled

def last_sync_failed(session: Session, scope: DepartmentScope) -> bool:
    if not scope.allows(Department.PURCHASE):
        return False
    run = status.newest(session, receipt_cache.PICKING)                      # without the one-time read of the NEM material returns
    return run is not None and run.status != STATUS_SUCCESS

def load(session: Session, scope: DepartmentScope) -> DropshipList:
    # The database drops rows that can never be listed; ``to_dropship`` still decides.
    rows, cut = receipt_cache.stream_rows(session, scope, receipt_cache.PICKING, receipt_cache.MAX_PICKINGS,
                                          where=(OdooRecord.data["state"].as_string().not_in(CLOSED_STATES),
                                                 OdooRecord.data["picking_type_code"].as_string() == TYPE_CODE))
    return build(rows, cut, session, scope)

def build(rows, cut: bool, session: Session, scope: DepartmentScope) -> DropshipList:
    found = [o for o in (to_dropship(r) for r in rows) if o is not None]
    found.sort(key=lambda o: (o.scheduled is None, o.scheduled or datetime.min, o.id))              # longest overdue first, then by id
    return DropshipList(tuple(found), cut, receipt_cache.receipt_as_of(session, scope), links_synced(session, scope, SYNC_FIELD))

def get_dropship_cache(request: Request) -> ReceiptListCache:
    return app_cache(request, "purchase_dropship_cache", load)

def delayed(found: ReceiptList, now: datetime) -> list[Dropship]:                          # longest overdue first
    return [o for o in found.receipts if o.scheduled is not None and overdue_by(o, now) >= MIN_OVERDUE]

def oldest_seconds(late: list[Dropship], now: datetime) -> int | None:
    return int(overdue_by(late[0], now).total_seconds()) if late else None

def listing(cache: ReceiptListCache, session: Session, scope: DepartmentScope, now: datetime, page: int, page_size: int,
            company: str | None = None) -> DropshipPage:
    found = cache.get(session, scope, now)
    mine = found if company in (None, COMPANY) else ReceiptList((), found.truncated, found.as_of)
    late = delayed(mine, now)
    start = (page - 1) * page_size
    shown = tuple(late[start:start + page_size])
    return DropshipPage(items=shown, products=_products(session, scope, [o.id for o in shown]), total=len(late),
                        oldest_seconds=oldest_seconds(late, now),
                        undated=sum(1 for o in mine.receipts if o.scheduled is None), truncated=found.truncated, as_of=found.as_of,
                        synced=getattr(found, "synced", False), last_failed=last_sync_failed(session, scope))
