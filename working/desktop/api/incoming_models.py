"""Typed, validated view of ``GET /purchases/incoming-qc-nem/ready`` (Incoming QC NEM - Ready for 48 hours or more).

Anything missing or of the wrong type is an ``UnexpectedResponse``. The Ready time is the one the DASHBOARD observed; the desktop never
calculates it and never treats it as a verified source-system transition time. A record link is accepted only if it is exactly the
stock.picking form link of that row's own record id on the configured base address.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from desktop.api.errors import UnexpectedResponse
from desktop.api.models import _mapping, _need
from desktop.api.purchase_models import LinkInfo, RECEIPT_MODEL, _count, _is_id, _name, parse_link_info, validate_record_link

MAX_ITEMS = 100
MAX_PRODUCTS = 10
ORIGIN_BASELINE, ORIGIN_TRANSITION = "baseline", "observed_transition"
ORIGINS = (ORIGIN_BASELINE, ORIGIN_TRANSITION)


@dataclass(frozen=True)
class IncomingRow:
    id: int
    number: str | None
    origin: str | None
    supplier: str | None
    purchase_order: str | None
    products: tuple[str, ...]
    product_count: int
    ready_since: str
    observed_seconds: int
    ready_origin: str
    reached_48h: bool
    scheduled_date: str | None
    link: str | None


@dataclass(frozen=True)
class IncomingPage:
    title: str
    min_hours: int
    items: tuple[IncomingRow, ...]
    total: int
    reached_total: int
    page: int
    page_size: int
    pages: int
    as_of: str | None
    link: LinkInfo


def _products(d) -> tuple[str, ...]:
    value = d.get("products")
    if not isinstance(value, list) or len(value) > MAX_PRODUCTS or any(not isinstance(p, str) for p in value):
        raise UnexpectedResponse()
    return tuple(value)


def _row(data: Any, base: str | None) -> IncomingRow:
    d = _mapping(data)
    record_id, seconds, count = _need(d, "id", int), _need(d, "observed_seconds", int), _need(d, "product_count", int)
    origin = _need(d, "ready_origin", str)
    if not _is_id(record_id) or seconds < 0 or count < 0 or origin not in ORIGINS:
        raise UnexpectedResponse()
    return IncomingRow(id=record_id, number=_need(d, "number", str, optional=True), origin=_need(d, "origin", str, optional=True),
                       supplier=_name(d, "supplier"), purchase_order=_name(d, "purchase_order"), products=_products(d), product_count=count,
                       ready_since=_need(d, "ready_since", str), observed_seconds=seconds, ready_origin=origin, reached_48h=_need(d, "reached_48h", bool),
                       scheduled_date=_need(d, "scheduled_date", str, optional=True),
                       link=validate_record_link(d.get("record_url"), record_id, base, RECEIPT_MODEL))


def parse_incoming_page(data: Any) -> IncomingPage:
    d = _mapping(data)
    link = parse_link_info(d.get("link"))
    items = d.get("items")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise UnexpectedResponse()
    return IncomingPage(title=_need(d, "title", str), min_hours=_count(d, "min_hours"), items=tuple(_row(i, link.base) for i in items),
                        total=_count(d, "total"), reached_total=_count(d, "reached_total"), page=_need(d, "page", int), page_size=_need(d, "page_size", int), pages=_count(d, "pages"),
                        as_of=_need(d, "as_of", str, optional=True), link=link)
