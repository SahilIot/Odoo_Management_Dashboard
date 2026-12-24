# Desktop application`s API response parsing layer
from __future__ import annotations
from dataclasses import dataclass
from typing import Any
from desktop.api.errors import UnexpectedResponse
from desktop.api.models import _mapping, _need
from desktop.api.nem_models import COMPANIES
from desktop.api.purchase_models import ALERT_MODEL, LinkInfo, _count, _is_id, _name, parse_link_info, validate_record_link

MAX_ITEMS = 100
ORIGIN_SOURCE, ORIGIN_OBSERVED = "source_status_time", "observed_change"
ORIGINS = (ORIGIN_SOURCE, ORIGIN_OBSERVED)
SYNCED, NEVER_SYNCED, SYNC_UNKNOWN = "yes", "no", "unknown"

@dataclass(frozen=True)
class AgingRow:
    id: int
    alert: str | None
    receipt: str | None
    supplier: str | None
    purchase_order: str | None
    product: str | None
    stage: str
    stage_entry: str
    entry_origin: str
    seconds_in_stage: int
    days_in_stage: int
    link: str | None
    verified: bool = True
    company: str | None = None

@dataclass(frozen=True)
class CompanySync:
    company: str
    synced: str
    last_failed: bool

@dataclass(frozen=True)
class AgingPage:
    title: str
    min_hours: int
    items: tuple[AgingRow, ...]
    total: int
    page: int
    page_size: int
    pages: int
    as_of: str | None
    link: LinkInfo
    sync: tuple[CompanySync, ...] = ()

def _row(data: Any, base: str | None) -> AgingRow:
    d = _mapping(data)
    record_id, seconds, days = _need(d, "id", int), _need(d, "seconds_in_stage", int), _need(d, "days_in_stage", int)
    origin = _need(d, "entry_origin", str)
    verified = d.get("verified", True)
    company = _need(d, "company", str, optional=True)
    if company not in (None, *COMPANIES):
        raise UnexpectedResponse()
    if not _is_id(record_id) or seconds < 0 or days < 0 or origin not in ORIGINS or type(verified) is not bool:
        raise UnexpectedResponse()
    return AgingRow(id=record_id, alert=_need(d, "alert", str, optional=True), receipt=_name(d, "receipt"), supplier=_name(d, "supplier"),
                    purchase_order=_name(d, "purchase_order"), product=_name(d, "product"), stage=_need(d, "stage", str),
                    stage_entry=_need(d, "stage_entry", str), entry_origin=origin, seconds_in_stage=seconds, days_in_stage=days,
                    link=validate_record_link(d.get("record_url"), record_id, base, ALERT_MODEL),
                    verified=verified, company=company)

def _sync(data: Any) -> tuple[CompanySync, ...]:
    if not isinstance(data, list):
        raise UnexpectedResponse()
    out = tuple(CompanySync(_need(d, "company", str), _need(d, "synced", str), _need(d, "last_failed", bool)) for d in map(_mapping, data))
    if len({s.company for s in out}) != len(out) or any(s.company not in COMPANIES or s.synced not in (SYNCED, NEVER_SYNCED, SYNC_UNKNOWN) for s in out):
        raise UnexpectedResponse()
    return out

def parse_aging_page(data: Any) -> AgingPage:
    d = _mapping(data)
    link = parse_link_info(d.get("link"))
    items = d.get("items")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise UnexpectedResponse()
    return AgingPage(title=_need(d, "title", str), min_hours=_count(d, "min_hours"), items=tuple(_row(i, link.base) for i in items),
                     total=_count(d, "total"), page=_need(d, "page", int), page_size=_need(d, "page_size", int), pages=_count(d, "pages"),
                     as_of=_need(d, "as_of", str, optional=True), link=link, sync=_sync(d.get("sync")))
