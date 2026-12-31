# Desktop response-model and validation layer for the overdue RFQs
from __future__ import annotations
from dataclasses import dataclass
from typing import Any
from desktop.api.errors import UnexpectedResponse
from desktop.api.models import _mapping, _need
from desktop.api.purchase_models import LinkInfo, ORDER_MODEL, _count, _is_id, _name, parse_link_info, validate_record_link

MAX_ITEMS = 100
RFQ, RFQ_SENT = "draft", "sent"

@dataclass(frozen=True)
class RfqFigures:
    draft: int = 0
    sent: int = 0
    nem: int = 0
    nei: int = 0
    other: int = 0                                       # of a company that is neither NEM nor NEI
    oldest_seconds: int | None = None
    undated: int = 0                                     # open RFQs without a readable creation time: not part of any total

@dataclass(frozen=True)
class RfqRow:
    id: int
    number: str | None
    vendor: str | None
    vendor_id: int | None
    company: str
    state: str
    state_label: str
    created: str
    age_days: int
    overdue_seconds: int
    link: str | None

@dataclass(frozen=True)
class RfqPage:
    items: tuple[RfqRow, ...]
    total: int
    page: int
    page_size: int
    pages: int
    as_of: str | None
    truncated: bool
    synced: bool
    figures: RfqFigures
    vendors: tuple[tuple[int, str], ...]                 # every vendor with an overdue RFQ, by name
    link: LinkInfo

def parse_figures(data: Any, total: int) -> RfqFigures:
    d = _mapping(data)
    out = RfqFigures(**{k: _count(d, k) for k in ("draft", "sent", "nem", "nei", "other", "undated")},
                     oldest_seconds=None if d.get("oldest_seconds") is None else _count(d, "oldest_seconds"))
    if out.draft + out.sent != total or out.nem + out.nei + out.other != total:
        raise UnexpectedResponse()                       # figures that do not add up are never shown
    return out

def _row(data: Any, base: str | None) -> RfqRow:
    d = _mapping(data)
    record_id, state, company = _need(d, "id", int), _need(d, "state", str), _need(d, "company", str)
    if not _is_id(record_id) or state not in (RFQ, RFQ_SENT) or not company:
        raise UnexpectedResponse()
    vendor = _name(d, "vendor")
    return RfqRow(id=record_id, number=_need(d, "number", str, optional=True), vendor=vendor, vendor_id=None if vendor is None else d["vendor"]["id"], company=company,
                  state=state, state_label=_need(d, "state_label", str), created=_need(d, "created", str), age_days=_count(d, "age_days"),
                  overdue_seconds=_count(d, "overdue_seconds"), link=validate_record_link(d.get("record_url"), record_id, base, ORDER_MODEL))

def _vendor(data: Any) -> tuple[int, str]:
    d = _mapping(data)
    vendor_id = _need(d, "id", int)
    if not _is_id(vendor_id):
        raise UnexpectedResponse()
    return vendor_id, _need(d, "name", str)

def parse_rfq_page(data: Any) -> RfqPage:
    d = _mapping(data)
    link, items, vendors, total = parse_link_info(d.get("link")), d.get("items"), d.get("vendors"), _count(d, "total")
    if not isinstance(items, list) or len(items) > MAX_ITEMS or not isinstance(vendors, list):
        raise UnexpectedResponse()
    return RfqPage(items=tuple(_row(i, link.base) for i in items), total=total, page=_need(d, "page", int), page_size=_need(d, "page_size", int), pages=_count(d, "pages"),
                   as_of=_need(d, "as_of", str, optional=True), truncated=_need(d, "truncated", bool), synced=_need(d, "synced", bool),
                   figures=parse_figures(d.get("figures"), total), vendors=tuple(_vendor(v) for v in vendors), link=link)
