"""Typed, validated views of the Delayed Goods Receipts JSON (``/purchases/receipts/*``).

Field names are exactly those of the backend response models (app/api/purchase_receipts.py). Anything missing or of the wrong type is an
``UnexpectedResponse`` (the page then shows an error, never guessed data). The Delay Count is shown exactly as Odoo stores it; the
desktop never calculates one. Remaining quantity arrives flagged as calculated. Record links are re-checked before they are used.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from desktop.api.errors import UnexpectedResponse
from desktop.api.models import _mapping, _need
from desktop.api.purchase_models import (LinkInfo, RECEIPT_MODEL, _count, _is_id, _name, parse_link_info, validate_record_link)

LEVELS = ("delayed", "highly_delayed", "critically_delayed")
GROUPS = ("open", "completed", "cancelled", "draft", "other")
VIEWS = ("open", "all")
RECEIVED_STATUSES = ("received", "not_received_yet", "unknown")
MAX_ITEMS = 200
MAX_MOVES = 500


@dataclass(frozen=True)
class ReceiptMeta:
    as_of: str | None
    timezone: str
    data_source: str
    delay_count_source: str
    cache_state: str
    sync_state: str
    complete: bool
    incomplete_reasons: tuple[str, ...]
    truncated: bool
    incoming_receipts_cached: int
    rows_without_usable_delay_count: int
    threshold: int


@dataclass(frozen=True)
class ReceiptSummary:
    total: int
    delayed: int
    highly_delayed: int
    critically_delayed: int
    more_than_10: int
    more_than_15: int
    open: int
    closed: int
    view: str
    state: str | None
    all_groups: dict
    link: LinkInfo
    meta: ReceiptMeta


@dataclass(frozen=True)
class ReceiptRow:
    id: int
    number: str | None
    delay_count: int
    alert_level: str
    alert_label: str
    state: str | None
    state_label: str
    is_open: bool
    state_group: str
    scheduled_date: str | None
    date_done: str | None
    created: str | None
    origin: str | None
    picking_type: str | None
    supplier: str | None
    destination: str | None
    responsible: str | None
    purchase_order: str | None
    purchase_order_id: int | None
    link: str | None


@dataclass(frozen=True)
class ReceiptPage:
    items: tuple[ReceiptRow, ...]
    total: int
    page: int
    page_size: int
    pages: int
    link: LinkInfo
    meta: ReceiptMeta


@dataclass(frozen=True)
class ReceiptOptions:
    suppliers: tuple[tuple[int, str], ...]
    states: tuple[tuple[str | None, str, int], ...]


@dataclass(frozen=True)
class ProductRow:
    id: int
    product: str | None
    unit: str | None
    ordered: str | None
    received: str | None
    received_status: str
    remaining: str | None
    remaining_is_calculated: bool


@dataclass(frozen=True)
class PurchaseOrderInfo:
    id: int
    number: str | None
    supplier: str | None
    buyer: str | None
    state: str | None
    state_label: str
    order_date: str | None
    link: str | None


@dataclass(frozen=True)
class ReceiptDetail:
    receipt: ReceiptRow
    products: tuple[ProductRow, ...]
    purchase_order: PurchaseOrderInfo | None
    purchase_order_note: str | None
    notes: tuple[str, ...]
    link: LinkInfo
    meta: ReceiptMeta


def _strings(d, key: str, limit: int = 20) -> tuple[str, ...]:
    items = d.get(key)
    if not isinstance(items, list) or len(items) > limit or not all(isinstance(i, str) for i in items):
        raise UnexpectedResponse()
    return tuple(items)


def parse_meta(data: Any) -> ReceiptMeta:
    d = _mapping(data)
    return ReceiptMeta(as_of=_need(d, "as_of", str, optional=True), timezone=_need(d, "timezone", str), data_source=_need(d, "data_source", str),
                       delay_count_source=_need(d, "delay_count_source", str), cache_state=_need(d, "cache_state", str),
                       sync_state=_need(d, "sync_state", str), complete=_need(d, "complete", bool),
                       incomplete_reasons=_strings(d, "incomplete_reasons"), truncated=_need(d, "truncated", bool),
                       incoming_receipts_cached=_count(d, "incoming_receipts_cached"),
                       rows_without_usable_delay_count=_count(d, "rows_without_usable_delay_count"), threshold=_count(d, "threshold"))


def parse_summary(data: Any) -> ReceiptSummary:
    d = _mapping(data)
    view, state = _need(d, "view", str), _need(d, "state", str, optional=True)
    groups = _mapping(d.get("all_groups"))
    if view not in VIEWS or set(groups) != set(GROUPS):
        raise UnexpectedResponse()
    return ReceiptSummary(**{k: _count(d, k) for k in ("total", "delayed", "highly_delayed", "critically_delayed", "more_than_10",
                                                       "more_than_15", "open", "closed")},
                          view=view, state=state, all_groups={g: _count(groups, g) for g in GROUPS},
                          link=parse_link_info(d.get("link")), meta=parse_meta(d.get("meta")))


def _ref_id(d, key: str) -> int | None:
    ref = d.get(key)
    if ref is None:
        return None
    ref = _mapping(ref)
    value = _need(ref, "id", int)
    return value if _is_id(value) else None


def _group(d) -> str:
    group = _need(d, "state_group", str)
    if group not in GROUPS:
        raise UnexpectedResponse()
    return group


def parse_receipt(data: Any, base: str | None) -> ReceiptRow:
    d = _mapping(data)
    record_id = _need(d, "id", int)
    count = _need(d, "delay_count", int)
    level = _need(d, "alert_level", str)
    if not _is_id(record_id) or count < 0 or level not in LEVELS:
        raise UnexpectedResponse()
    return ReceiptRow(id=record_id, number=_need(d, "number", str, optional=True), delay_count=count, alert_level=level,
                      alert_label=_need(d, "alert_label", str), state=_need(d, "state", str, optional=True),
                      state_label=_need(d, "state_label", str), is_open=_need(d, "is_open", bool), state_group=_group(d),
                      scheduled_date=_need(d, "scheduled_date", str, optional=True), date_done=_need(d, "date_done", str, optional=True),
                      created=_need(d, "created", str, optional=True), origin=_need(d, "origin", str, optional=True),
                      picking_type=_name(d, "picking_type"), supplier=_name(d, "supplier"), destination=_name(d, "destination"),
                      responsible=_name(d, "responsible"), purchase_order=_name(d, "purchase_order"),
                      purchase_order_id=_ref_id(d, "purchase_order"),
                      link=validate_record_link(d.get("record_url"), record_id, base, RECEIPT_MODEL))


def parse_page(data: Any) -> ReceiptPage:
    d = _mapping(data)
    link = parse_link_info(d.get("link"))
    items = d.get("items")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise UnexpectedResponse()
    return ReceiptPage(tuple(parse_receipt(i, link.base) for i in items), _count(d, "total"), _need(d, "page", int), _need(d, "page_size", int),
                       _count(d, "pages"), link, parse_meta(d.get("meta")))


def parse_options(data: Any) -> ReceiptOptions:
    d = _mapping(data)
    suppliers, states = d.get("suppliers"), d.get("states")
    if not isinstance(suppliers, list) or len(suppliers) > 1000 or not isinstance(states, list) or len(states) > 20:
        raise UnexpectedResponse()
    return ReceiptOptions(tuple((_need(_mapping(i), "id", int), _need(_mapping(i), "name", str)) for i in suppliers),
                          tuple((_need(_mapping(i), "state", str, optional=True), _need(_mapping(i), "label", str), _count(_mapping(i), "count"))
                                for i in states))


def _received_status(d) -> str:
    status = _need(d, "received_status", str)
    if status not in RECEIVED_STATUSES:
        raise UnexpectedResponse()
    return status


def _product(data: Any) -> ProductRow:
    d = _mapping(data)
    return ProductRow(id=_need(d, "id", int), product=_name(d, "product"), unit=_name(d, "unit"), ordered=_need(d, "ordered", str, optional=True),
                      received=_need(d, "received", str, optional=True), received_status=_received_status(d), remaining=_need(d, "remaining", str, optional=True),
                      remaining_is_calculated=_need(d, "remaining_is_calculated", bool))


def _order(data: Any, base: str | None) -> PurchaseOrderInfo | None:
    if data is None:
        return None
    d = _mapping(data)
    record_id = _need(d, "id", int)
    if not _is_id(record_id):
        raise UnexpectedResponse()
    return PurchaseOrderInfo(id=record_id, number=_need(d, "number", str, optional=True), supplier=_name(d, "supplier"), buyer=_name(d, "buyer"),
                             state=_need(d, "state", str, optional=True), state_label=_need(d, "state_label", str),
                             order_date=_need(d, "order_date", str, optional=True),
                             link=validate_record_link(d.get("record_url"), record_id, base))


def parse_detail(data: Any) -> ReceiptDetail:
    d = _mapping(data)
    link = parse_link_info(d.get("link"))
    products = d.get("products")
    if not isinstance(products, list) or len(products) > MAX_MOVES:
        raise UnexpectedResponse()
    return ReceiptDetail(receipt=parse_receipt(d.get("receipt"), link.base), products=tuple(_product(p) for p in products),
                         purchase_order=_order(d.get("purchase_order"), link.base),
                         purchase_order_note=_need(d, "purchase_order_note", str, optional=True), notes=_strings(d, "notes"),
                         link=link, meta=parse_meta(d.get("meta")))
