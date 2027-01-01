# Desktop response-model and validation layer for the dashboard overview: the key figures and what the nine cards show
from __future__ import annotations
from dataclasses import dataclass
from typing import Any
from desktop.api.aging_models import CompanySync, _sync
from desktop.api.errors import UnexpectedResponse
from desktop.api.job_work_models import JobWorkFigures, parse_figures as parse_job_work_figures
from desktop.api.material_return_models import NOT_CONFIRMED as TYPE_NOT_CONFIRMED, NOT_SYNCED as TYPE_NOT_SYNCED, _check
from desktop.api.models import _mapping, _need
from desktop.api.purchase_models import _count
from desktop.api.rfq_models import RfqFigures, parse_figures
from desktop.api.sync_models import AREAS

LIST_KEYS = ("nem", "backorder", "ready", "aging", "gr", "dropship", "returns", "rfq", "jobwork")
CRITICAL, OVERDUE = "critical", "overdue"
NOT_SYNCED, NOT_CONFIRMED, TRUNCATED = "not_synced", "not_confirmed", "truncated"

@dataclass(frozen=True)
class CardFigures:
    total: int
    as_of: str | None
    unverified_total: int = 0
    unavailable_total: int = 0                           # Backorders only: Ready receipts without a Waiting-to-Ready date
    synced: bool = True
    last_failed: bool = False
    oldest_seconds: int | None = None
    sync: tuple[CompanySync, ...] = ()
    nei_total: int = 0
    nem_total: int = 0
    unreadable: int = 0
    nei_check: str = "ok"
    nem_check: str = "ok"
    figures: RfqFigures | JobWorkFigures = RfqFigures()  # Overdue RFQs and JW Out only

    @property
    def problem(self) -> str | None:                     # Material Returns only
        return next((c for c in (TYPE_NOT_SYNCED, TYPE_NOT_CONFIRMED) if c in (self.nei_check, self.nem_check)), None)

@dataclass(frozen=True)
class OverviewList:
    key: str
    severity: str
    total: int
    counted: int
    problem: str | None
    as_of: str | None

@dataclass(frozen=True)
class Overview:
    total: int
    critical: int
    overdue: int
    unverified: int
    lists: tuple[OverviewList, ...]
    cards: dict[str, CardFigures]
    confirmed_at: str | None                             # every figure is confirmed up to this moment
    versions: tuple[tuple[str, int], ...]                # of the stored data; compared with the versions in the sync status

    def list_of(self, key: str) -> OverviewList:
        return next(x for x in self.lists if x.key == key)

    def incomplete(self, severity: str | None = None) -> tuple[OverviewList, ...]:          # lists whose count may still grow
        return tuple(x for x in self.lists if x.problem is not None and severity in (None, x.severity))

def _one_of(value: str, allowed: tuple) -> str:
    if value not in allowed:
        raise UnexpectedResponse()
    return value

def _list(data: Any) -> OverviewList:
    d = _mapping(data)
    problem = _need(d, "problem", str, optional=True)
    out = OverviewList(key=_one_of(_need(d, "key", str), LIST_KEYS), severity=_one_of(_need(d, "severity", str), (CRITICAL, OVERDUE)), total=_count(d, "total"),
                       counted=_count(d, "counted"), problem=None if problem is None else _one_of(problem, (NOT_SYNCED, NOT_CONFIRMED, TRUNCATED)),
                       as_of=_need(d, "as_of", str, optional=True))
    if out.counted > out.total:
        raise UnexpectedResponse()
    return out

def _cards(d: dict, lists: tuple[OverviewList, ...], unverified: int) -> dict[str, CardFigures]:
    dropship, returns, rfq, jobwork = _mapping(d.get("dropship")), _mapping(d.get("returns")), *(next(x for x in lists if x.key == key) for key in ("rfq", "jobwork"))
    more = {"ready": {"unverified_total": unverified}, "backorder": {"synced": _need(d, "backorder_synced", bool), "unavailable_total": _count(d, "backorder_unavailable")}, "aging": {"sync": _sync(d.get("aging_sync"))},
            "dropship": {"synced": _need(dropship, "synced", bool), "last_failed": _need(dropship, "last_failed", bool),
                         "oldest_seconds": None if dropship.get("oldest_seconds") is None else _count(dropship, "oldest_seconds")},
            "returns": {"nei_total": _count(returns, "nei_total"), "nem_total": _count(returns, "nem_total"), "unreadable": _count(returns, "unreadable"),
                        "nei_check": _check(returns, "nei_check"), "nem_check": _check(returns, "nem_check")},
            "rfq": {"synced": rfq.problem != NOT_SYNCED, "figures": parse_figures(d.get("rfq"), rfq.total)},
            "jobwork": {"figures": parse_job_work_figures(d.get("job_work"), jobwork.total)}}
    return {x.key: CardFigures(total=x.total, as_of=x.as_of, **more.get(x.key, {})) for x in lists}

def parse_overview(data: Any) -> Overview:
    d = _mapping(data)
    lists, versions = d.get("lists"), _mapping(d.get("versions"))
    if not isinstance(lists, list):
        raise UnexpectedResponse()
    lists, unverified = tuple(_list(x) for x in lists), _count(d, "unverified")
    if tuple(x.key for x in lists) != LIST_KEYS:
        raise UnexpectedResponse()
    out = Overview(total=_count(d, "total"), critical=_count(d, "critical"), overdue=_count(d, "overdue"), unverified=unverified, lists=lists,
                   cards=_cards(d, lists, unverified), confirmed_at=_need(d, "confirmed_at", str, optional=True), versions=tuple((a, _count(versions, a)) for a in AREAS))
    returns = out.cards["returns"]
    if out.critical + out.overdue != out.total or sum(x.counted for x in lists) != out.total or returns.nei_total + returns.nem_total != returns.total:
        raise UnexpectedResponse()                       # figures that do not add up are never shown
    return out
