# Desktop response-model and validation layer for PO Receipt backorders
from __future__ import annotations
from dataclasses import dataclass
from typing import Any
from desktop.api.errors import UnexpectedResponse
from desktop.api.models import _mapping, _need
from desktop.api.nem_models import COMPANIES
from desktop.api.purchase_models import LinkInfo, RECEIPT_MODEL, _count, _is_id, _name, parse_link_info, validate_record_link

MAX_ITEMS = 100

@dataclass(frozen=True)
class BackorderRow:
    id: int
    number: str | None
    company: str
    original: str | None
    purchase_order: str | None
    supplier: str | None
    created: str
    pending_seconds: int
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
    link: LinkInfo


def _row(data: Any, base: str | None) -> BackorderRow:
    d = _mapping(data)
    record_id, pending, company = _need(d, "id", int), _need(d, "pending_seconds", int), _need(d, "company", str)
    if not _is_id(record_id) or pending < 0 or company not in COMPANIES:
        raise UnexpectedResponse()
    return BackorderRow(id=record_id, number=_need(d, "number", str, optional=True), company=company, original=_name(d, "original"),
                        purchase_order=_name(d, "purchase_order"), supplier=_name(d, "supplier"), created=_need(d, "created", str),
                        pending_seconds=pending, state=_need(d, "state", str), state_label=_need(d, "state_label", str),
                        link=validate_record_link(d.get("record_url"), record_id, base, RECEIPT_MODEL))


def parse_backorder_page(data: Any) -> BackorderPage:
    d = _mapping(data)
    link = parse_link_info(d.get("link"))
    items = d.get("items")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise UnexpectedResponse()
    return BackorderPage(title=_need(d, "title", str), min_hours=_count(d, "min_hours"), items=tuple(_row(i, link.base) for i in items),
                         total=_count(d, "total"), page=_need(d, "page", int), page_size=_need(d, "page_size", int), pages=_count(d, "pages"),
                         as_of=_need(d, "as_of", str, optional=True), truncated=_need(d, "truncated", bool), synced=_need(d, "synced", bool), link=link)
