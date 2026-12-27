# Dashboard overview - the records of the seven existing lists, each record counted once.
# Which records are listed is decided only by the lists themselves; nothing here adds, removes or re-judges a record.
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Mapping, Sequence
from sqlalchemy.orm import Session
from app.auth.scope import DepartmentScope
from app.purchases import backorders, dropship, gr_aging, incoming_qc, material_returns, nem_delays, rules, stage_aging
from app.purchases.links import ALERT_MODEL, RECEIPT_MODEL
from app.purchases.list_cache import ReceiptListCache
from app.purchases.receipts import STATE_LABELS
from app.sync import alert_coverage

CRITICAL, OVERDUE = "critical", "overdue"
# The lists in the order of the dashboard's cards, with the priority their card has always had: red is critical, amber is overdue.
# A record in several lists is counted once, with the highest priority of its lists; between lists of the same priority the first one here counts it.
PRIORITY = {"nem": CRITICAL, "backorder": OVERDUE, "ready": OVERDUE, "aging": CRITICAL, "gr": OVERDUE, "dropship": OVERDUE, "returns": OVERDUE}
RANK = {CRITICAL: 0, OVERDUE: 1}
ACTION_LIMIT = 8
READ_SIZE = 1000                           # records per read of one list; every list is read completely
NOT_SYNCED, NOT_CONFIRMED, TRUNCATED = material_returns.NOT_SYNCED, material_returns.NOT_CONFIRMED, "truncated"       # why the count of a list may not be complete
# What the age of a record is counted from. Each list keeps its own measure.
FROM_CREATION, FROM_STAGE, FROM_READY, FROM_SCHEDULE = "created", "stage_entry", "ready_since", "scheduled"

@dataclass(frozen=True)
class Entry:                               # one record as one list shows it
    model: str
    id: int
    number: str | None
    company: str | None
    supplier: tuple[int, str] | None
    status: str
    age_seconds: int | None
    age_from: str
    delay_count: int | None = None
    verified: bool = True

    @property
    def key(self) -> tuple[str, int]:      # two different Odoo models can use the same id
        return self.model, self.id

@dataclass(frozen=True)
class ListFound:
    entries: tuple[Entry, ...]             # in the list's own order
    problem: str | None = None

@dataclass(frozen=True)
class Record:
    entry: Entry
    severity: str
    lists: tuple[str, ...]                 # every list that shows the record; the first one is the list that counts it

@dataclass(frozen=True)
class ListSummary:
    key: str
    severity: str
    total: int                             # the same number as on the list's card
    counted: int                           # records that this list adds to the overview; the rest is counted by another list
    problem: str | None
    first: Record | None                   # its first record that the overview does not show anywhere else

@dataclass(frozen=True)
class Overview:
    critical: int
    overdue: int
    unverified: int                        # Ready receipts without a verifiable Ready time: in no list, so never part of the total
    action: tuple[Record, ...]
    lists: tuple[ListSummary, ...]

    @property
    def total(self) -> int:
        return self.critical + self.overdue

@dataclass(frozen=True)
class Caches:
    nem: ReceiptListCache
    backorder: ReceiptListCache
    gr: ReceiptListCache
    dropship: ReceiptListCache
    returns: ReceiptListCache

#  counting each record once
def urgency(record: Record) -> tuple:
    age = record.entry.age_seconds
    return RANK[record.severity], age is None, -(age or 0), tuple(PRIORITY).index(record.lists[0]), record.entry.id

def combine(found: Mapping[str, ListFound], unverified: int = 0, limit: int = ACTION_LIMIT) -> Overview:
    shown_in: dict[tuple[str, int], dict[str, Entry]] = {}
    for key in PRIORITY:
        for entry in found[key].entries:
            shown_in.setdefault(entry.key, {})[key] = entry
    records: dict[tuple[str, int], Record] = {}
    for identity, entries in shown_in.items():
        lists = tuple(sorted(entries, key=lambda k: RANK[PRIORITY[k]]))              # stable: equal priorities keep the order of PRIORITY
        records[identity] = Record(entries[lists[0]], PRIORITY[lists[0]], lists)
    action = tuple(sorted(records.values(), key=urgency)[:limit])
    used = {r.entry.key for r in action}
    summaries = []
    for key, severity in PRIORITY.items():
        entries = found[key].entries
        first = next((e for e in entries if e.key not in used), None)
        if first is not None:
            used.add(first.key)
        summaries.append(ListSummary(key, severity, len({e.key for e in entries}), sum(1 for r in records.values() if r.lists[0] == key), found[key].problem,
                                     None if first is None else Record(first, records[first.key].severity, records[first.key].lists)))
    per = {s: sum(1 for r in records.values() if r.severity == s) for s in RANK}
    return Overview(per[CRITICAL], per[OVERDUE], unverified, action, tuple(summaries))

#  reading the existing lists
def _every(read: Callable[[int, int], Any]) -> tuple[Any, list]:
    page, found = 1, read(1, READ_SIZE)
    items = list(found.items)
    while found.items and len(items) < found.total:
        page += 1
        found = read(page, READ_SIZE)
        items.extend(found.items)
    return found, items

def _problem(as_of: datetime | None, truncated: bool = False, synced: bool = True) -> str | None:
    return NOT_SYNCED if as_of is None or not synced else TRUNCATED if truncated else None

def _seconds(age) -> int:
    return max(0, int(age.total_seconds()))

def _nem(cache: ReceiptListCache, session: Session, scope: DepartmentScope, now: datetime) -> ListFound:
    found, now = cache.get(session, scope, now), rules.as_utc(now)
    return ListFound(tuple(Entry(RECEIPT_MODEL, r.id, r.number, nem_delays.company_of(r.picking_type), r.supplier, STATE_LABELS.get(r.state, "Other"),
                                 None if r.created is None else _seconds(now - r.created), FROM_CREATION, delay_count=r.delay_count)
                           for r in found.receipts), _problem(found.as_of, found.truncated))

def _transfer_problem(page: Any) -> str | None:
    return _problem(page.as_of, page.truncated, getattr(page, "synced", True))

def _returns_problem(page: Any) -> str | None:
    checks = page.checks.values()
    return next((c for c in (material_returns.NOT_SYNCED, material_returns.NOT_CONFIRMED) if c in checks), None) or _transfer_problem(page)

def _transfers(read: Callable[[int, int], Any], age: Callable[[Any], Any], age_from: str, *, company: str | None = None, other: Callable[[Any], str] = lambda o: "Other",
               problem: Callable[[Any], str | None] = _transfer_problem) -> ListFound:
    page, items = _every(read)
    return ListFound(tuple(Entry(RECEIPT_MODEL, o.id, o.number, company or o.company, getattr(o, "supplier", None), STATE_LABELS.get(o.state) or other(o),
                                 _seconds(age(o)), age_from) for o in items), problem(page))

def _aging_problem(statuses: Sequence) -> str | None:
    synced = {s.synced for s in statuses}
    return NOT_SYNCED if "no" in synced else NOT_CONFIRMED if "unknown" in synced else None

def read(session: Session, scope: DepartmentScope, now: datetime, caches: Caches) -> Overview:
    at = (session, scope, now)
    ready, waiting = _every(lambda p, n: incoming_qc.listing(*at, p, n))
    _, alerts = _every(lambda p, n: stage_aging.listing(*at, p, n))
    return combine({
        "nem": _nem(caches.nem, *at),
        "backorder": _transfers(lambda p, n: backorders.listing(caches.backorder, *at, p, n), lambda b: backorders.age_of(b, now), FROM_CREATION),
        "ready": ListFound(tuple(Entry(RECEIPT_MODEL, i.id, i.number, i.company, i.supplier, STATE_LABELS["assigned"], i.observed_seconds, FROM_READY) for i in waiting),
                           _problem(ready.as_of)),
        "aging": ListFound(tuple(Entry(ALERT_MODEL, i.id, i.alert, i.company, i.supplier, i.stage, i.seconds_in_stage, FROM_STAGE, verified=i.verified) for i in alerts),
                           _aging_problem(alert_coverage.statuses(session))),
        "gr": _transfers(lambda p, n: gr_aging.listing(caches.gr, *at, p, n), lambda g: gr_aging.age_of(g, now), FROM_CREATION),
        "dropship": _transfers(lambda p, n: dropship.listing(caches.dropship, *at, p, n), lambda o: dropship.overdue_by(o, now), FROM_SCHEDULE,
                               company=dropship.COMPANY),
        "returns": _transfers(lambda p, n: material_returns.listing(caches.returns, *at, p, n), lambda o: material_returns.age_of(o, now), FROM_CREATION,
                              other=lambda o: o.state, problem=_returns_problem),
    }, unverified=ready.unverified_total)
