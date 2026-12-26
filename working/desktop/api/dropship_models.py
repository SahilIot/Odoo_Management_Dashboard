# Desktop response-model and validation layer for NEI Dropship delayed orders
from __future__ import annotations
from dataclasses import dataclass
from typing import Any
from desktop.api.errors import UnexpectedResponse
from desktop.api.models import _mapping, _need
from desktop.api.purchase_models import LinkInfo, RECEIPT_MODEL, _count, _is_id, _name, parse_link_info, validate_record_link

MAX_ITEMS = 100
COMPANY = "NEI"

@dataclass(frozen=True)
class DropshipRow:
    id: int
    number: str | None
    company: str
    purchase_order: str | None
    sales_order: str | None
    supplier: str | None
    products: tuple[str, ...]
    product_count: int
    scheduled_date: str
    overdue_seconds: int
    state: str
    state_label: str
    link: str | None

@dataclass(frozen=True)
class DropshipPage:
    title: str
    min_hours: int
    items: tuple[DropshipRow, ...]
    total: int
    oldest_seconds: int | None
    undated: int
    page: int
    page_size: int
    pages: int
    as_of: str | None
    truncated: bool
    synced: bool
    last_failed: bool
    link: LinkInfo

def _row(data: Any, base: str | None) -> DropshipRow:
    d = _mapping(data)
    record_id, products = _need(d, "id", int), _need(d, "products", list)
    if not _is_id(record_id) or _need(d, "company", str) != COMPANY or not all(isinstance(p, str) for p in products):
        raise UnexpectedResponse()
    return DropshipRow(id=record_id, number=_need(d, "number", str, optional=True), company=COMPANY, purchase_order=_name(d, "purchase_order"),
                       sales_order=_name(d, "sales_order"), supplier=_name(d, "supplier"), products=tuple(products), product_count=_count(d, "product_count"),
                       scheduled_date=_need(d, "scheduled_date", str), overdue_seconds=_count(d, "overdue_seconds"), state=_need(d, "state", str),
                       state_label=_need(d, "state_label", str), link=validate_record_link(d.get("record_url"), record_id, base, RECEIPT_MODEL))

def parse_dropship_page(data: Any) -> DropshipPage:
    d = _mapping(data)
    link = parse_link_info(d.get("link"))
    items = d.get("items")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise UnexpectedResponse()
    return DropshipPage(title=_need(d, "title", str), min_hours=_count(d, "min_hours"), items=tuple(_row(i, link.base) for i in items),
                        total=_count(d, "total"), oldest_seconds=None if d.get("oldest_seconds") is None else _count(d, "oldest_seconds"),
                        undated=_count(d, "undated"), page=_need(d, "page", int), page_size=_need(d, "page_size", int), pages=_count(d, "pages"),
                        as_of=_need(d, "as_of", str, optional=True), truncated=_need(d, "truncated", bool), synced=_need(d, "synced", bool),
                        last_failed=_need(d, "last_failed", bool), link=link)
