# Job Work Out - Ready transfers of the types "NEM- Job Work Out" and "NEI- Job Work Out" that have waited 72 hours or more.
# The time counts as on the Backorders list: with "Back Order of" filled from the creation of the transfer itself, with it empty from the moment the
# source system's own status history shows it going from Waiting to Ready. Without such an entry it has no date: listed apart, never as overdue.
from __future__ import annotations
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from fastapi import Request
from sqlalchemy.orm import Session
from app.auth.scope import DepartmentScope, scoped_receipt_records
from app.models.sync import OdooRecord
from app.models.tracking import READY_STATE
from app.purchases import rules
from app.purchases.backorders import BY_CREATION, BY_READY, LINK, NO_DATE, SEVERITY, age_of, ready_times  # noqa: F401
from app.purchases.list_cache import ReceiptList, ReceiptListCache, app_cache
from app.purchases.material_returns import NOT_CONFIRMED, NOT_SYNCED, OK
from app.purchases.receipts import _text
from app.sync import receipt_cache, status
from app.sync.approved_fields import JOB_WORK_CODE, JOB_WORK_COMPANIES
from app.sync.ready_tracking import is_ordinary_job_work, job_work_company

MIN_AGE = timedelta(hours=72)              # "72 hours or more": exactly 72 hours is included
COMPANIES = tuple(JOB_WORK_COMPANIES.values())
READ = {"NEM": status.job_work_read, "NEI": status.nei_job_work_read}      # each company has a first read of its own

@dataclass(frozen=True)
class JobWork:
    id: int
    number: str | None
    company: str
    original: tuple[int, str] | None       # the transfer this one was split from. None: "Back Order of" is empty
    source: str | None                     # the source document
    vendor: tuple[int, str] | None
    created: datetime | None
    basis: str
    since: datetime | None                 # the delay counts from here; None only for NO_DATE
    state: str = READY_STATE

@dataclass(frozen=True)
class JobWorkList(ReceiptList):
    undated: tuple = ()                    # Ready transfers without a date to count from
    # Company -> OK, NOT_SYNCED (its first read is not done) or NOT_CONFIRMED (the data does not hold exactly one type with its name)
    checks: dict[str, str] = field(default_factory=dict)

@dataclass(frozen=True)
class Figures:                             # of the overdue transfers; each one is of exactly one company
    totals: dict[str, int]
    undated: int
    oldest_seconds: int | None
    checks: dict[str, str]

@dataclass(frozen=True)
class JobWorkPage:
    items: tuple[JobWork, ...]
    total: int
    figures: Figures                       # of the chosen company; not only of this page
    vendors: tuple[tuple[int, str, int], ...]      # id, name and number of listed transfers, by name
    truncated: bool
    as_of: datetime | None

def to_job_work(row, ready: dict[int, datetime]) -> JobWork | None:
    d = row.data if isinstance(row.data, dict) else {}
    company = job_work_company(d)
    if not rules.valid_record_id(row.odoo_id) or company is None or d.get("state") != READY_STATE:
        return None
    original, created = rules.relation_pair(d.get(LINK)), rules.parse_odoo_datetime(d.get("create_date"))
    if original is not None:
        since, basis = created, BY_CREATION
    else:                                                # an unreadable link is never taken for an empty one
        since, basis = ready.get(row.odoo_id) if is_ordinary_job_work(d) else None, BY_READY
    return JobWork(id=row.odoo_id, number=_text(d.get("name")), company=company, original=original, source=_text(d.get("origin")), vendor=rules.relation_pair(d.get("partner_id")),
                   created=created, basis=basis if since is not None else NO_DATE, since=since)

def check_types(session: Session, scope: DepartmentScope) -> dict[str, str]:
    name, type_id = (OdooRecord.data["picking_type_id"][i].as_string() for i in (1, 0))
    rows = scoped_receipt_records(scope).where(OdooRecord.model == receipt_cache.PICKING, name.in_(JOB_WORK_COMPANIES))
    known = Counter(JOB_WORK_COMPANIES[n] for n, _ in session.execute(rows.with_only_columns(name, type_id).distinct()))
    return {c: NOT_SYNCED if not READ[c](session, receipt_cache.PICKING) else OK if known[c] == 1 else NOT_CONFIRMED for c in COMPANIES}

def load(session: Session, scope: DepartmentScope) -> JobWorkList:
    # The database drops rows that can never be listed; ``to_job_work`` still decides.
    rows, cut = receipt_cache.stream_rows(session, scope, receipt_cache.PICKING, receipt_cache.MAX_PICKINGS,
                                          where=(OdooRecord.data["state"].as_string() == READY_STATE,
                                                 OdooRecord.data["picking_type_code"].as_string() == JOB_WORK_CODE))
    return build(rows, cut, session, scope)

def build(rows, cut: bool, session: Session, scope: DepartmentScope) -> JobWorkList:
    ready = ready_times(session)
    found = [o for o in (to_job_work(r, ready) for r in rows) if o is not None]
    dated = sorted((o for o in found if o.since is not None), key=lambda o: (o.since, o.id))      # longest delay first, then by id
    return JobWorkList(tuple(dated), cut, receipt_cache.receipt_as_of(session, scope), tuple(sorted((o for o in found if o.since is None), key=lambda o: o.id)),
                       check_types(session, scope))

def get_job_work_cache(request: Request) -> ReceiptListCache:
    return app_cache(request, "purchase_job_work_cache", load)

def pending(found: ReceiptList, now: datetime, company: str | None = None) -> list[JobWork]:
    return [o for o in found.receipts if age_of(o, now) >= MIN_AGE and company in (None, o.company)]

def undated(found: ReceiptList, company: str | None = None) -> list[JobWork]:
    return [o for o in getattr(found, "undated", ()) if company in (None, o.company)]

def checks_of(found: ReceiptList) -> dict[str, str]:
    return {c: getattr(found, "checks", {}).get(c, NOT_SYNCED) for c in COMPANIES}

def problem_of(checks: dict[str, str]) -> str | None:
    return next((c for c in (NOT_SYNCED, NOT_CONFIRMED) if c in checks.values()), None)

def figures(found: ReceiptList, now: datetime, company: str | None = None) -> Figures:
    late = pending(found, now, company)
    counted = Counter(o.company for o in late)
    return Figures({c: counted[c] for c in COMPANIES}, len(undated(found, company)), max((int(age_of(o, now).total_seconds()) for o in late), default=None), checks_of(found))

def listing(cache: ReceiptListCache, session: Session, scope: DepartmentScope, now: datetime, page: int, page_size: int, *,
            company: str | None = None, dates: str | None = None, vendor: int | None = None) -> JobWorkPage:
    found = cache.get(session, scope, now, status.versions(session)[status.RECEIPTS])
    eligible = undated(found, company) if dates == NO_DATE else pending(found, now, company)
    counted = Counter(o.vendor[0] for o in eligible if o.vendor is not None)
    names = {o.vendor[0]: o.vendor[1] for o in eligible if o.vendor is not None}
    chosen = [o for o in eligible if vendor is None or (o.vendor is not None and o.vendor[0] == vendor)]
    start = (page - 1) * page_size
    return JobWorkPage(tuple(chosen[start:start + page_size]), len(chosen), figures(found, now, company),
                       tuple((i, names[i], counted[i]) for i in sorted(names, key=lambda i: (names[i].casefold(), i))), found.truncated, found.as_of)
