"""Typed, validated view of ``GET /purchases/receipts/nem-delayed`` (PO Receipt NEM - Delayed Orders).

Anything missing or of the wrong type is an ``UnexpectedResponse``. The Delay Count is the number Odoo stores; the desktop never
calculates one. The Odoo link is accepted only if it is exactly the stock.picking form link of that row's own record id on the
configured base address.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from desktop.api.errors import UnexpectedResponse
from desktop.api.models import _mapping, _need
from desktop.api.purchase_models import LinkInfo, RECEIPT_MODEL, _count, _is_id, _name, parse_link_info, validate_record_link

MAX_ITEMS = 100


@dataclass(frozen=True)
class NemRow:
    id: int
    number: str | None
    supplier: str | None
    delay_count: int
    state: str | None
    state_label: str
    scheduled_date: str | None
    purchase_order: str | None
    responsible: str | None
    link: str | None


@dataclass(frozen=True)
class NemPage:
    title: str
    min_delay_count: int
    items: tuple[NemRow, ...]
    total: int
    page: int
    page_size: int
    pages: int
    as_of: str | None
    truncated: bool
    link: LinkInfo


def _row(data: Any, base: str | None) -> NemRow:
    d = _mapping(data)
    record_id, count = _need(d, "id", int), _need(d, "delay_count", int)
    if not _is_id(record_id) or count < 0:
        raise UnexpectedResponse()
    return NemRow(id=record_id, number=_need(d, "number", str, optional=True), supplier=_name(d, "supplier"), delay_count=count,
                  state=_need(d, "state", str, optional=True), state_label=_need(d, "state_label", str),
                  scheduled_date=_need(d, "scheduled_date", str, optional=True), purchase_order=_name(d, "purchase_order"),
                  responsible=_name(d, "responsible"), link=validate_record_link(d.get("record_url"), record_id, base, RECEIPT_MODEL))


def parse_nem_page(data: Any) -> NemPage:
    d = _mapping(data)
    link = parse_link_info(d.get("link"))
    items = d.get("items")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise UnexpectedResponse()
    return NemPage(title=_need(d, "title", str), min_delay_count=_count(d, "min_delay_count"), items=tuple(_row(i, link.base) for i in items),
                   total=_count(d, "total"), page=_need(d, "page", int), page_size=_need(d, "page_size", int), pages=_count(d, "pages"),
                   as_of=_need(d, "as_of", str, optional=True), truncated=_need(d, "truncated", bool), link=link)
