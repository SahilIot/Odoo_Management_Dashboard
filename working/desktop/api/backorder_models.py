# Desktop response-model and validation layer for PO Receipt backorders
from __future__ import annotations
from dataclasses import dataclass
from typing import Any
from desktop.api.errors import UnexpectedResponse
from desktop.api.models import _mapping, _need
from desktop.api.nem_models import COMPANIES
from desktop.api.purchase_models import LinkInfo, RECEIPT_MODEL, _count, _is_id, _name, parse_link_info, validate_record_link

MAX_ITEMS = 100
BY_CREATION, BY_READY, NO_DATE = "created", "ready", "unavailable"
SEVERITIES = ("overdue",)

@dataclass(frozen=True)
class BackorderRow:
    id: int
    number: str | None
    company: str
    original: str | None
    purchase_order: str | None
    supplier: str | None
    created: str | None
    basis: str
    since: str | None
    pending_seconds: int | None
    severity: str | None
    state: str
    state_label: str
    link: str | None

@dataclass(frozen=True)
class BackorderPage:
    title: str
    min_hours: int
    items: tuple[BackorderRow, ...]
    total: int
    page: int
    page_size: int
    pages: int
    as_of: str | None
    truncated: bool
    synced: bool
    unavailable_total: int
    link: LinkInfo

def _row(data: Any, base: str | None) -> BackorderRow:
    d = _mapping(data)
    record_id, pending, company = _need(d, "id", int), _need(d, "pending_seconds", int, optional=True), _need(d, "company", str)
    basis, since, severity = _need(d, "basis", str), _need(d, "since", str, optional=True), _need(d, "severity", str, optional=True)
    original, dated = _name(d, "original"), basis in (BY_CREATION, BY_READY)
    if not _is_id(record_id) or company not in COMPANIES or not (dated or basis == NO_DATE) or (pending is not None and pending < 0):
        raise UnexpectedResponse()
    if any((x is not None) != dated for x in (since, pending, severity)) or (severity is not None and severity not in SEVERITIES):
        raise UnexpectedResponse()                       # without a date there is no delay, and no delay without a date
    if (original is not None) != (basis == BY_CREATION):
        raise UnexpectedResponse()
    return BackorderRow(id=record_id, number=_need(d, "number", str, optional=True), company=company, original=original,
                        purchase_order=_name(d, "purchase_order"), supplier=_name(d, "supplier"), created=_need(d, "created", str, optional=True),
                        basis=basis, since=since, pending_seconds=pending, severity=severity, state=_need(d, "state", str), state_label=_need(d, "state_label", str),
                        link=validate_record_link(d.get("record_url"), record_id, base, RECEIPT_MODEL))

def parse_backorder_page(data: Any) -> BackorderPage:
    d = _mapping(data)
    link = parse_link_info(d.get("link"))
    items = d.get("items")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise UnexpectedResponse()
    return BackorderPage(title=_need(d, "title", str), min_hours=_count(d, "min_hours"), items=tuple(_row(i, link.base) for i in items),
                         total=_count(d, "total"), page=_need(d, "page", int), page_size=_need(d, "page_size", int), pages=_count(d, "pages"),
                         as_of=_need(d, "as_of", str, optional=True), truncated=_need(d, "truncated", bool), synced=_need(d, "synced", bool),
                         unavailable_total=_count(d, "unavailable_total"), link=link)
