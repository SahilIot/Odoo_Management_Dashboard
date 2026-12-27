# Desktop response-model and validation layer for the dashboard overview
from __future__ import annotations
from dataclasses import dataclass
from typing import Any
from desktop.api.errors import UnexpectedResponse
from desktop.api.models import _mapping, _need
from desktop.api.nem_models import COMPANIES
from desktop.api.purchase_models import ALERT_MODEL, LINKABLE_MODELS, LinkInfo, _count, _is_id, _name, parse_link_info, validate_record_link

LIST_KEYS = ("nem", "backorder", "ready", "aging", "gr", "dropship", "returns")
CRITICAL, OVERDUE = "critical", "overdue"
CREATED, STAGE_ENTRY, READY_SINCE, SCHEDULED = "created", "stage_entry", "ready_since", "scheduled"
NOT_SYNCED, NOT_CONFIRMED, TRUNCATED = "not_synced", "not_confirmed", "truncated"
MAX_ACTION = 50

@dataclass(frozen=True)
class OverviewRecord:
    model: str
    id: int
    number: str | None
    company: str | None
    supplier: str | None
    severity: str
    lists: tuple[str, ...]                 # the first one counts the record
    status: str
    age_seconds: int | None
    age_from: str
    delay_count: int | None
    verified: bool
    link: str | None

@dataclass(frozen=True)
class OverviewList:
    key: str
    severity: str
    total: int
    counted: int
    problem: str | None
    first: OverviewRecord | None

@dataclass(frozen=True)
class Overview:
    total: int
    critical: int
    overdue: int
    unverified: int
    action: tuple[OverviewRecord, ...]
    lists: tuple[OverviewList, ...]
    link: LinkInfo

    def list_of(self, key: str) -> OverviewList:
        return next(x for x in self.lists if x.key == key)

    def incomplete(self, severity: str | None = None) -> tuple[OverviewList, ...]:          # lists whose count may still grow
        return tuple(x for x in self.lists if x.problem is not None and severity in (None, x.severity))

def _one_of(value: str, allowed: tuple) -> str:
    if value not in allowed:
        raise UnexpectedResponse()
    return value

def _optional_count(d: dict, key: str) -> int | None:
    return None if d.get(key) is None else _count(d, key)

def _record(data: Any, base: str | None) -> OverviewRecord:
    d = _mapping(data)
    model, record_id = _one_of(_need(d, "model", str), LINKABLE_MODELS), _need(d, "id", int)
    company, lists = _need(d, "company", str, optional=True), d.get("lists")
    if not _is_id(record_id) or company not in (None, *COMPANIES) or not isinstance(lists, list) or not lists or len(set(map(str, lists))) != len(lists):
        raise UnexpectedResponse()
    lists = tuple(_one_of(k, LIST_KEYS) for k in lists)
    if (model == ALERT_MODEL) != ("aging" in lists):
        raise UnexpectedResponse()
    return OverviewRecord(model=model, id=record_id, number=_need(d, "number", str, optional=True), company=company, supplier=_name(d, "supplier"),
                          severity=_one_of(_need(d, "severity", str), (CRITICAL, OVERDUE)), lists=lists, status=_need(d, "status", str),
                          age_seconds=_optional_count(d, "age_seconds"), age_from=_one_of(_need(d, "age_from", str), (CREATED, STAGE_ENTRY, READY_SINCE, SCHEDULED)),
                          delay_count=_optional_count(d, "delay_count"), verified=_need(d, "verified", bool),
                          link=validate_record_link(d.get("record_url"), record_id, base, model))

def _list(data: Any, base: str | None) -> OverviewList:
    d = _mapping(data)
    problem, first = _need(d, "problem", str, optional=True), d.get("first")
    out = OverviewList(key=_one_of(_need(d, "key", str), LIST_KEYS), severity=_one_of(_need(d, "severity", str), (CRITICAL, OVERDUE)), total=_count(d, "total"),
                       counted=_count(d, "counted"), problem=None if problem is None else _one_of(problem, (NOT_SYNCED, NOT_CONFIRMED, TRUNCATED)),
                       first=None if first is None else _record(first, base))
    if out.counted > out.total or (out.first is not None and out.key not in out.first.lists):
        raise UnexpectedResponse()
    return out

def parse_overview(data: Any) -> Overview:
    d = _mapping(data)
    link, action, lists = parse_link_info(d.get("link")), d.get("action"), d.get("lists")
    if not isinstance(action, list) or len(action) > MAX_ACTION or not isinstance(lists, list):
        raise UnexpectedResponse()
    out = Overview(total=_count(d, "total"), critical=_count(d, "critical"), overdue=_count(d, "overdue"), unverified=_count(d, "unverified"),
                   action=tuple(_record(r, link.base) for r in action), lists=tuple(_list(x, link.base) for x in lists), link=link)
    if tuple(x.key for x in out.lists) != LIST_KEYS or out.critical + out.overdue != out.total or sum(x.counted for x in out.lists) != out.total:
        raise UnexpectedResponse()                       # figures that do not add up are never shown
    return out
