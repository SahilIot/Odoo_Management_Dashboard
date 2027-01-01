# Dashboard overview - the figures of the nine lists, each record counted once.
# Which records are listed is decided only by the lists themselves; nothing here adds, removes or re-judges a record. Only ids are compared:
# no name, supplier, product or link is read.
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Mapping, Sequence
from sqlalchemy.orm import Session
from app.auth.scope import DepartmentScope
from app.purchases import backorders, dropship, gr_aging, incoming_qc, job_work, material_returns, overdue_rfqs, stage_aging
from app.purchases.links import ALERT_MODEL, MODEL as ORDER_MODEL, RECEIPT_MODEL
from app.purchases.list_cache import ReceiptList, ReceiptListCache
from app.sync import alert_coverage, status
from app.sync.alert_coverage import CompanySync

CRITICAL, OVERDUE = "critical", "overdue"
# The lists in the order of the dashboard's cards, with the priority their card has always had: red is critical, amber is overdue.
# A record in several lists is counted once, with the highest priority of its lists; between lists of the same priority the first one here counts it.
PRIORITY = {"nem": CRITICAL, "backorder": OVERDUE, "ready": OVERDUE, "aging": CRITICAL, "gr": OVERDUE, "dropship": OVERDUE, "returns": OVERDUE,
            "rfq": OVERDUE, "jobwork": OVERDUE}
MODEL_OF = {"aging": ALERT_MODEL, "rfq": ORDER_MODEL}      # every other list holds receipts; ids are only compared within one model
RANK = {CRITICAL: 0, OVERDUE: 1}
NOT_SYNCED, NOT_CONFIRMED, TRUNCATED = material_returns.NOT_SYNCED, material_returns.NOT_CONFIRMED, "truncated"       # why the count of a list may not be complete

@dataclass(frozen=True)
class ListFound:
    ids: Iterable[int]
    problem: str | None = None
    as_of: datetime | None = None

@dataclass(frozen=True)
class ListSummary:
    key: str
    severity: str
    total: int                             # the same number as on the list's card
    counted: int                           # records that this list adds to the overview; the rest is counted by another list
    problem: str | None
    as_of: datetime | None

@dataclass(frozen=True)
class Details:                             # what a card says besides its count, exactly as in the answer of its own list
    backorder_synced: bool = False
    backorder_unavailable: int = 0
    dropship_synced: bool = False
    dropship_failed: bool = False
    dropship_oldest_seconds: int | None = None
    aging_sync: tuple[CompanySync, ...] = ()
    return_totals: Mapping[str, int] | None = None
    return_checks: Mapping[str, str] | None = None
    returns_unreadable: int = 0
    rfq: overdue_rfqs.RfqTotals = overdue_rfqs.RfqTotals()
    rfq_undated: int = 0
    job_work: job_work.Figures | None = None

@dataclass(frozen=True)
class Overview:
    critical: int
    overdue: int
    unverified: int                        # Ready receipts without a verifiable Ready time: in no list, so never part of the total
    lists: tuple[ListSummary, ...]
    details: Details = Details()
    confirmed_at: datetime | None = None   # every figure is confirmed up to this moment: the oldest of the last successful syncs
    versions: Mapping[str, int] | None = None      # of the stored data, read before the figures: they are at least as new as this

    @property
    def total(self) -> int:
        return self.critical + self.overdue

#  counting each record once
def combine(found: Mapping[str, ListFound]) -> tuple[int, int, tuple[ListSummary, ...]]:
    listed = {key: set(found[key].ids) for key in PRIORITY}
    counted: dict[str, int] = {}
    seen: dict[str, set[int]] = {RECEIPT_MODEL: set(), ALERT_MODEL: set(), ORDER_MODEL: set()}
    for key in sorted(PRIORITY, key=lambda k: RANK[PRIORITY[k]]):                    # stable: equal priorities keep the order of PRIORITY
        before = seen[MODEL_OF.get(key, RECEIPT_MODEL)]
        counted[key] = len(listed[key] - before)
        before |= listed[key]
    per = {s: sum(counted[k] for k in PRIORITY if PRIORITY[k] == s) for s in RANK}
    return per[CRITICAL], per[OVERDUE], tuple(ListSummary(k, s, len(listed[k]), counted[k], found[k].problem, found[k].as_of) for k, s in PRIORITY.items())

#  reading the existing lists
def _problem(as_of: datetime | None, truncated: bool = False, synced: bool = True) -> str | None:
    return NOT_SYNCED if as_of is None or not synced else TRUNCATED if truncated else None

def _aging_problem(statuses: Sequence[CompanySync]) -> str | None:
    synced = {s.synced for s in statuses}
    return NOT_SYNCED if "no" in synced else NOT_CONFIRMED if "unknown" in synced else None

def read(session: Session, scope: DepartmentScope, now: datetime, cache: ReceiptListCache) -> Overview:
    versions, confirmed_at = status.versions(session), status.last_success(session)          # before the data, so neither can be newer than it
    found = getattr(cache.get(session, scope, now, versions[status.RECEIPTS]), "lists", {})
    of = lambda key: found.get(key) or ReceiptList((), False, None)
    listed = lambda key, records, problem=None: ListFound([r.id for r in records], problem or _problem(of(key).as_of, of(key).truncated, getattr(of(key), "synced", True)),
                                                          of(key).as_of)
    late, returns, checks = dropship.delayed(of("dropship"), now), material_returns.pending(of("returns"), now), material_returns.checks_of(of("returns"))
    ready, unverified, ready_as_of = incoming_qc.listed_ids(session, scope, now)
    (aging, aging_as_of), companies = stage_aging.listed_ids(session, scope, now), alert_coverage.statuses(session)
    rfqs = overdue_rfqs.read(session, scope, now)
    transfers, transfer_figures = job_work.pending(of("jobwork"), now), job_work.figures(of("jobwork"), now)
    critical, overdue, lists = combine({
        "nem": listed("nem", of("nem").receipts),
        "backorder": listed("backorder", backorders.pending(of("backorder"), now)),
        "ready": ListFound(ready, _problem(ready_as_of), ready_as_of),
        "aging": ListFound(aging, _aging_problem(companies), aging_as_of),
        "gr": listed("gr", gr_aging.pending(of("gr"), now)),
        "dropship": listed("dropship", late),
        "returns": listed("returns", returns, next((c for c in (NOT_SYNCED, NOT_CONFIRMED) if c in checks.values()), None)),
        "rfq": ListFound([r.id for r in rfqs.rfqs], rfqs.problem, rfqs.as_of),
        "jobwork": listed("jobwork", transfers, job_work.problem_of(transfer_figures.checks)),
    })
    return Overview(critical, overdue, unverified, lists, Details(
        backorder_synced=getattr(of("backorder"), "synced", False), backorder_unavailable=len(backorders.undated(of("backorder"))), dropship_synced=getattr(of("dropship"), "synced", False),
        dropship_failed=dropship.last_sync_failed(session, scope), dropship_oldest_seconds=dropship.oldest_seconds(late, now), aging_sync=companies,
        return_totals=material_returns.company_totals(returns), return_checks=checks, returns_unreadable=material_returns.unreadable(of("returns")),
        rfq=overdue_rfqs.totals(rfqs.rfqs, now), rfq_undated=rfqs.undated,
        job_work=transfer_figures),
        confirmed_at, versions)
