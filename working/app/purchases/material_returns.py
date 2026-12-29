# Material Return to Store - open orders created more than 24 hours ago (NEI and NEM).
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from fastapi import Request
from sqlalchemy import func
from sqlalchemy.orm import Session
from app.auth.scope import DepartmentScope, scoped_receipt_records
from app.models.sync import OdooRecord
from app.purchases import rules
from app.purchases.backorders import CLOSED_STATES
from app.purchases.list_cache import ReceiptList, ReceiptListCache, app_cache
from app.purchases.receipts import _text
from app.sync import receipt_cache, status
from app.sync.approved_fields import MATERIAL_RETURN_COMPANIES

MIN_AGE = timedelta(hours=24)              # "more than 24 hours": exactly 24 hours is NOT included
OK = "ok"
NOT_SYNCED = "not_synced"                  # the orders of this company's type have not been read completely yet
NOT_CONFIRMED = "not_confirmed"            # the synchronised data does not hold exactly one operation type with this exact name

@dataclass(frozen=True)
class MaterialReturn:
    id: int
    number: str | None
    company: str
    created: datetime | None
    state: str | None

@dataclass(frozen=True)
class MaterialReturnList(ReceiptList):
    checks: dict[str, str] = field(default_factory=dict)

@dataclass(frozen=True)
class MaterialReturnPage:
    items: tuple[MaterialReturn, ...]
    total: int
    company_totals: dict[str, int]         # always both companies, whatever company is asked for
    unreadable: int                        # open orders without a readable creation date or status: never called late, only counted
    truncated: bool
    as_of: datetime | None
    checks: dict[str, str]                 # company -> OK, NOT_SYNCED or NOT_CONFIRMED

def company_of(picking_type: tuple[int, str] | None) -> str | None:
    if picking_type is None:
        return None
    return MATERIAL_RETURN_COMPANIES.get(picking_type[1])                        # the full name, with its warehouse

def to_return(row) -> MaterialReturn | None:
    if not rules.valid_record_id(row.odoo_id):
        return None
    d = row.data if isinstance(row.data, dict) else {}
    company, state = company_of(rules.relation_pair(d.get("picking_type_id"))), d.get("state")
    if company is None or state in CLOSED_STATES:
        return None
    return MaterialReturn(id=row.odoo_id, number=_text(d.get("name")), company=company, created=rules.parse_odoo_datetime(d.get("create_date")),
                          state=_text(state))

def is_readable(o: MaterialReturn) -> bool:
    return o.created is not None and o.state is not None

def age_of(o: MaterialReturn, now: datetime) -> timedelta:
    return rules.as_utc(now) - o.created

def type_checks(session: Session, scope: DepartmentScope) -> dict[str, str]:
    """A name that matches nothing (renamed, or another database) must not look like "no orders", so each type is looked up among all records, finished ones too."""
    name, type_id = (OdooRecord.data["picking_type_id"][i].as_string() for i in (1, 0))
    rows = scoped_receipt_records(scope).where(OdooRecord.model == receipt_cache.PICKING, name.in_(MATERIAL_RETURN_COMPANIES))
    known = [MATERIAL_RETURN_COMPANIES[n] for n, _ in session.execute(rows.with_only_columns(name, type_id).distinct())]
    synced = {"NEI": status.last_full(session, receipt_cache.PICKING)[0] is not None, "NEM": status.backfilled(session, receipt_cache.PICKING)}
    return {c: NOT_SYNCED if not synced[c] else OK if known.count(c) == 1 else NOT_CONFIRMED for c in MATERIAL_RETURN_COMPANIES.values()}

def load(session: Session, scope: DepartmentScope) -> MaterialReturnList:
    # The database drops rows that can never be listed; ``to_return`` still decides. A missing status is kept, so that it can be counted.
    rows, cut = receipt_cache.stream_rows(session, scope, receipt_cache.PICKING, receipt_cache.MAX_PICKINGS,
                                          where=(func.coalesce(OdooRecord.data["state"].as_string(), "").not_in(CLOSED_STATES),
                                                 OdooRecord.data["picking_type_id"][1].as_string().in_(MATERIAL_RETURN_COMPANIES)))
    return build(rows, cut, session, scope)

def build(rows, cut: bool, session: Session, scope: DepartmentScope) -> MaterialReturnList:
    found = [o for o in (to_return(r) for r in rows) if o is not None]
    found.sort(key=lambda o: (o.created is None, rules.as_utc(o.created or datetime.min), o.id))     # oldest first, then by id
    return MaterialReturnList(tuple(found), cut, receipt_cache.receipt_as_of(session, scope), type_checks(session, scope))

def get_material_return_cache(request: Request) -> ReceiptListCache:
    return app_cache(request, "purchase_material_return_cache", load)

def pending(found: ReceiptList, now: datetime) -> list[MaterialReturn]:
    return [o for o in found.receipts if is_readable(o) and age_of(o, now) > MIN_AGE]

def company_totals(late: list[MaterialReturn]) -> dict[str, int]:
    return {c: sum(1 for o in late if o.company == c) for c in MATERIAL_RETURN_COMPANIES.values()}

def unreadable(found: ReceiptList, company: str | None = None) -> int:
    return sum(1 for o in found.receipts if not is_readable(o) and company in (None, o.company))

def checks_of(found: ReceiptList) -> dict[str, str]:
    return {c: getattr(found, "checks", {}).get(c, NOT_SYNCED) for c in MATERIAL_RETURN_COMPANIES.values()}

def listing(cache: ReceiptListCache, session: Session, scope: DepartmentScope, now: datetime, page: int, page_size: int,
            company: str | None = None) -> MaterialReturnPage:
    found = cache.get(session, scope, now)
    late = pending(found, now)
    mine = [o for o in late if company in (None, o.company)]
    start = (page - 1) * page_size
    return MaterialReturnPage(items=tuple(mine[start:start + page_size]), total=len(mine),
                              company_totals=company_totals(late), unreadable=unreadable(found, company),
                              truncated=found.truncated, as_of=found.as_of, checks=checks_of(found))
