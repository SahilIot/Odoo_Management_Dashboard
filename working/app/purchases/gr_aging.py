# GR Entries - Pending 3+ days (NEM and NEI)
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta
from fastapi import Request
from sqlalchemy.orm import Session
from app.auth.scope import DepartmentScope
from app.models.sync import OdooRecord
from app.purchases import rules
from app.purchases.list_cache import ReceiptList, ReceiptListCache, app_cache
from app.purchases.receipts import _text
from app.sync import receipt_cache
from app.sync.approved_fields import GR_OPERATION_COMPANIES

MIN_AGE = timedelta(hours=72)
PENDING_STATES = ("draft", "waiting", "confirmed", "assigned")

_COMPANY_BY_TYPE = {name.casefold(): company for name, company in GR_OPERATION_COMPANIES.items()}

def company_of(picking_type: tuple[int, str] | None) -> str | None:
    if picking_type is None:
        return None
    return _COMPANY_BY_TYPE.get(picking_type[1].rsplit(": ", 1)[-1].strip().casefold())

def is_gr_type(picking_type: tuple[int, str] | None) -> bool:
    return company_of(picking_type) is not None

utc = rules.as_utc

@dataclass(frozen=True)
class GrEntry:
    id: int
    number: str | None
    state: str
    created: datetime
    purchase: tuple[int, str] | None
    supplier: tuple[int, str] | None
    source: tuple[int, str] | None
    destination: tuple[int, str] | None
    company: str

def to_gr(row) -> GrEntry | None:
    if not rules.valid_record_id(row.odoo_id):
        return None
    d = row.data if isinstance(row.data, dict) else {}
    state, created = d.get("state"), rules.parse_odoo_datetime(d.get("create_date"))
    if state not in PENDING_STATES or created is None or not is_gr_type(rules.relation_pair(d.get("picking_type_id"))):
        return None
    return GrEntry(id=row.odoo_id, number=_text(d.get("name")), state=state, created=created, purchase=rules.relation_pair(d.get("purchase_id")),
                   supplier=rules.relation_pair(d.get("partner_id")), source=rules.relation_pair(d.get("location_id")),
                   destination=rules.relation_pair(d.get("location_dest_id")),
                   company=company_of(rules.relation_pair(d.get("picking_type_id"))))

def age_of(r: GrEntry, now: datetime) -> timedelta:
    return utc(now) - r.created

@dataclass(frozen=True)
class GrPage:
    items: tuple
    total: int
    truncated: bool
    as_of: datetime | None

def load(session: Session, scope: DepartmentScope) -> ReceiptList:
    # The database drops rows that are not pending; ``to_gr`` below still decides.
    rows, cut = receipt_cache.stream_rows(session, scope, receipt_cache.PICKING, receipt_cache.MAX_PICKINGS,
                                          where=(OdooRecord.data["state"].as_string().in_(PENDING_STATES),))
    return build(rows, cut, session, scope)

def build(rows, cut: bool, session: Session, scope: DepartmentScope) -> ReceiptList:
    found = [g for g in (to_gr(r) for r in rows) if g is not None]
    found.sort(key=lambda r: (r.created, r.id))                                  # oldest first, then by id
    return ReceiptList(tuple(found), cut, receipt_cache.receipt_as_of(session, scope))

def get_gr_cache(request: Request) -> ReceiptListCache:
    return app_cache(request, "purchase_gr_cache", load)

def pending(found: ReceiptList, now: datetime, company: str | None = None) -> list[GrEntry]:
    return [r for r in found.receipts if age_of(r, now) >= MIN_AGE and company in (None, r.company)]

def listing(cache: ReceiptListCache, session: Session, scope: DepartmentScope, now: datetime, page: int, page_size: int,
            company: str | None = None) -> GrPage:
    found = cache.get(session, scope, now)
    eligible = pending(found, now, company)
    start = (page - 1) * page_size
    return GrPage(tuple(eligible[start:start + page_size]), len(eligible), found.truncated, found.as_of)
