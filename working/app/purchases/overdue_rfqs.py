# Overdue RFQs - purchase orders in the status RFQ or RFQ Sent, created 72 hours or more ago (NEM and NEI).
# The time counts from the creation in the source system. Only the present status decides; what an order was before does not matter.
from __future__ import annotations
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from sqlalchemy import or_
from sqlalchemy.orm import Session
from app.auth.roles import Department
from app.auth.scope import DepartmentScope, scoped_order_records
from app.models.sync import SOURCE_TEST, OdooRecord, SyncState
from app.purchases import rules
from app.purchases.links import MODEL
from app.purchases.receipts import _text
from app.sync import status
from app.sync.approved_fields import QUALITY_COMPANIES as COMPANIES, RFQ_STATES

MIN_AGE = timedelta(hours=72)              # exactly 72 hours is included
RFQ, RFQ_SENT = RFQ_STATES
OTHER = "other"                            # an order of any other company: listed under its own name, in neither NEM nor NEI
MAX_RFQS = 20_000
ODOO_TIME = "%Y-%m-%d %H:%M:%S"            # as Odoo sends it, in UTC: text order is time order
TIME_PATTERN = "____-__-__ __:__:__"      # anything else is no time and has to be looked at, not left out

@dataclass(frozen=True)
class Rfq:
    id: int
    number: str | None
    vendor: tuple[int, str] | None
    company: str                           # NEM, NEI or the name of another company
    state: str
    created: datetime

@dataclass(frozen=True)
class RfqList:
    rfqs: tuple[Rfq, ...] = ()             # oldest first, then by id
    synced: bool = False                   # false until the small first read is done
    truncated: bool = False
    undated: int = 0                       # in one of the two statuses, but without a readable creation time: counted apart, never as overdue
    as_of: datetime | None = None

    @property
    def problem(self) -> str | None:
        return "not_synced" if not self.synced else "truncated" if self.truncated else None

@dataclass(frozen=True)
class RfqTotals:
    draft: int = 0
    sent: int = 0
    nem: int = 0
    nei: int = 0
    other: int = 0
    oldest_seconds: int | None = None

@dataclass(frozen=True)
class RfqPage:
    items: tuple[Rfq, ...]
    total: int
    totals: RfqTotals
    vendors: tuple[tuple[int, str, int], ...]      # id, name and number of overdue RFQs, by name
    found: RfqList

def company_of(value: tuple[int, str] | None) -> str:
    return COMPANIES.get(value[1].strip(), value[1]) if value is not None else "Unknown"

def to_rfq(odoo_id: int, data) -> Rfq | None:
    d = data if isinstance(data, dict) else {}
    created = rules.parse_odoo_datetime(d.get("create_date"))
    if d.get("state") not in RFQ_STATES or created is None or not rules.valid_record_id(odoo_id):
        return None
    return Rfq(id=odoo_id, number=_text(d.get("name")), vendor=rules.relation_pair(d.get("partner_id")), company=company_of(rules.relation_pair(d.get("company_id"))),
               state=d["state"], created=created)

def age_of(r: Rfq, now: datetime) -> timedelta:
    return rules.as_utc(now) - r.created

def read(session: Session, scope: DepartmentScope, now: datetime) -> RfqList:
    # The database picks the few orders in question; an RFQ that is not old enough yet, or any other order, is never loaded.
    if not scope.allows(Department.PURCHASE):
        return RfqList()
    latest = (rules.as_utc(now) - MIN_AGE).strftime(ODOO_TIME)
    created = OdooRecord.data["create_date"].as_string()
    stmt = (scoped_order_records(scope).where(OdooRecord.data["state"].as_string().in_(RFQ_STATES),
                                             or_(created <= latest, created.is_(None), created.not_like(TIME_PATTERN)))
            .with_only_columns(OdooRecord.odoo_id, OdooRecord.data).order_by(OdooRecord.odoo_id).limit(MAX_RFQS + 1))
    rows = session.execute(stmt).all()
    known = [to_rfq(odoo_id, data) for odoo_id, data in rows[:MAX_RFQS]]
    late = sorted((r for r in known if r is not None and age_of(r, now) >= MIN_AGE), key=lambda r: (r.created, r.id))
    state = session.get(SyncState, (SOURCE_TEST, MODEL), populate_existing=True)
    return RfqList(tuple(late), status.started(session, MODEL), len(rows) > MAX_RFQS, sum(r is None for r in known), state.last_success_at if state is not None else None)

def totals(rfqs: tuple[Rfq, ...] | list[Rfq], now: datetime) -> RfqTotals:
    states, companies = Counter(r.state for r in rfqs), Counter(r.company for r in rfqs)
    nem, nei = companies["NEM"], companies["NEI"]
    return RfqTotals(draft=states[RFQ], sent=states[RFQ_SENT], nem=nem, nei=nei, other=len(rfqs) - nem - nei,
                     oldest_seconds=max((int(age_of(r, now).total_seconds()) for r in rfqs), default=None))

def listing(session: Session, scope: DepartmentScope, now: datetime, page: int, page_size: int, *, company: str | None = None, state: str | None = None,
            vendor: int | None = None) -> RfqPage:
    found = read(session, scope, now)
    mine = [r for r in found.rfqs if company in (None, r.company) and state in (None, r.state)]
    counted = Counter(r.vendor[0] for r in mine if r.vendor is not None)
    names = {r.vendor[0]: r.vendor[1] for r in mine if r.vendor is not None}
    chosen = [r for r in mine if vendor is None or (r.vendor is not None and r.vendor[0] == vendor)]
    start = (page - 1) * page_size
    return RfqPage(tuple(chosen[start:start + page_size]), len(chosen), totals(chosen, now),
                   tuple((i, names[i], counted[i]) for i in sorted(names, key=lambda i: (names[i].casefold(), i))), found)
