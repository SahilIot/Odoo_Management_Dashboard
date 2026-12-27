# Desktop response-model and validation layer for Material Return to Store
from __future__ import annotations
from dataclasses import dataclass
from typing import Any
from desktop.api.errors import UnexpectedResponse
from desktop.api.models import _mapping, _need
from desktop.api.nem_models import COMPANIES
from desktop.api.purchase_models import LinkInfo, RECEIPT_MODEL, _count, _is_id, parse_link_info, validate_record_link

MAX_ITEMS = 100
OK, NOT_SYNCED, NOT_CONFIRMED = "ok", "not_synced", "not_confirmed"

@dataclass(frozen=True)
class MaterialReturnRow:
    id: int
    number: str | None
    company: str
    created: str
    pending_seconds: int
    state: str
    state_label: str
    link: str | None

@dataclass(frozen=True)
class MaterialReturnPage:
    title: str
    min_hours: int
    items: tuple[MaterialReturnRow, ...]
    total: int
    nei_total: int
    nem_total: int
    unreadable: int
    page: int
    page_size: int
    pages: int
    as_of: str | None
    truncated: bool
    nei_check: str
    nem_check: str
    link: LinkInfo

    @property
    def problem(self) -> str | None:                     # why the counts may not be complete
        return next((c for c in (NOT_SYNCED, NOT_CONFIRMED) if c in (self.nei_check, self.nem_check)), None)

def _check(d: dict, key: str) -> str:
    value = _need(d, key, str)
    if value not in (OK, NOT_SYNCED, NOT_CONFIRMED):
        raise UnexpectedResponse()
    return value

def _row(data: Any, base: str | None) -> MaterialReturnRow:
    d = _mapping(data)
    record_id, company = _need(d, "id", int), _need(d, "company", str)
    if not _is_id(record_id) or company not in COMPANIES:
        raise UnexpectedResponse()
    return MaterialReturnRow(id=record_id, number=_need(d, "number", str, optional=True), company=company, created=_need(d, "created", str),
                             pending_seconds=_count(d, "pending_seconds"), state=_need(d, "state", str), state_label=_need(d, "state_label", str),
                             link=validate_record_link(d.get("record_url"), record_id, base, RECEIPT_MODEL))

def parse_material_return_page(data: Any) -> MaterialReturnPage:
    d = _mapping(data)
    link = parse_link_info(d.get("link"))
    items = d.get("items")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise UnexpectedResponse()
    return MaterialReturnPage(title=_need(d, "title", str), min_hours=_count(d, "min_hours"), items=tuple(_row(i, link.base) for i in items),
                              total=_count(d, "total"), nei_total=_count(d, "nei_total"), nem_total=_count(d, "nem_total"),
                              unreadable=_count(d, "unreadable"), page=_need(d, "page", int), page_size=_need(d, "page_size", int),
                              pages=_count(d, "pages"), as_of=_need(d, "as_of", str, optional=True), truncated=_need(d, "truncated", bool),
                              nei_check=_check(d, "nei_check"), nem_check=_check(d, "nem_check"), link=link)
