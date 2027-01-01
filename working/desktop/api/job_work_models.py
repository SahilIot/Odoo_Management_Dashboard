# Desktop response-model and validation layer for Job Work Out of NEM and NEI
from __future__ import annotations
from dataclasses import dataclass
from typing import Any
from desktop.api.backorder_models import BY_CREATION, BY_READY, NO_DATE, SEVERITIES
from desktop.api.errors import UnexpectedResponse
from desktop.api.material_return_models import NOT_CONFIRMED, NOT_SYNCED, OK, _check
from desktop.api.models import _mapping, _need
from desktop.api.nem_models import COMPANIES
from desktop.api.purchase_models import LinkInfo, RECEIPT_MODEL, _count, _is_id, _name, parse_link_info, validate_record_link
from desktop.api.rfq_models import _vendor

MAX_ITEMS = 100
READY = "assigned"

@dataclass(frozen=True)
class JobWorkFigures:
    nem: int = 0
    nei: int = 0
    unavailable: int = 0                                 # Ready transfers without a date to count from: not part of any total
    oldest_seconds: int | None = None
    nem_check: str = OK
    nei_check: str = OK

    @property
    def problem(self) -> str | None:                     # the count of at least one company may not be complete
        return next((c for c in (NOT_SYNCED, NOT_CONFIRMED) if c in (self.nem_check, self.nei_check)), None)

@dataclass(frozen=True)
class JobWorkRow:
    id: int
    number: str | None
    company: str
    original: str | None
    source_document: str | None
    vendor: str | None
    vendor_id: int | None
    created: str | None
    basis: str
    since: str | None
    pending_seconds: int | None
    severity: str | None
    state: str
    state_label: str
    link: str | None

@dataclass(frozen=True)
class JobWorkPage:
    items: tuple[JobWorkRow, ...]
    total: int
    page: int
    page_size: int
    pages: int
    as_of: str | None
    truncated: bool
    figures: JobWorkFigures
    vendors: tuple[tuple[int, str], ...]                 # every vendor with a listed transfer, by name
    link: LinkInfo

def parse_figures(data: Any, total: int | None = None) -> JobWorkFigures:
    d = _mapping(data)
    out = JobWorkFigures(nem=_count(d, "nem"), nei=_count(d, "nei"), unavailable=_count(d, "unavailable"), nem_check=_check(d, "nem_check"), nei_check=_check(d, "nei_check"),
                         oldest_seconds=None if d.get("oldest_seconds") is None else _count(d, "oldest_seconds"))
    if (total is not None and out.nem + out.nei != total) or (out.oldest_seconds is None) != (out.nem + out.nei == 0):
        raise UnexpectedResponse()                       # figures that do not add up are never shown
    return out

def _row(data: Any, base: str | None) -> JobWorkRow:
    d = _mapping(data)
    record_id, pending, basis = _need(d, "id", int), _need(d, "pending_seconds", int, optional=True), _need(d, "basis", str)
    since, severity, original, vendor = _need(d, "since", str, optional=True), _need(d, "severity", str, optional=True), _name(d, "original"), _name(d, "vendor")
    dated, company = basis in (BY_CREATION, BY_READY), _need(d, "company", str)
    if not _is_id(record_id) or company not in COMPANIES or _need(d, "state", str) != READY or not (dated or basis == NO_DATE) or (pending is not None and pending < 0):
        raise UnexpectedResponse()
    if any((x is not None) != dated for x in (since, pending, severity)) or (severity is not None and severity not in SEVERITIES):
        raise UnexpectedResponse()                       # without a date there is no delay, and no delay without a date
    if (basis == BY_CREATION and original is None) or (basis == BY_READY and original is not None):
        raise UnexpectedResponse()
    return JobWorkRow(id=record_id, number=_need(d, "number", str, optional=True), company=company, original=original, source_document=_need(d, "source_document", str, optional=True),
                      vendor=vendor, vendor_id=None if vendor is None else d["vendor"]["id"], created=_need(d, "created", str, optional=True), basis=basis, since=since,
                      pending_seconds=pending, severity=severity, state=READY, state_label=_need(d, "state_label", str),
                      link=validate_record_link(d.get("record_url"), record_id, base, RECEIPT_MODEL))

def parse_job_work_page(data: Any) -> JobWorkPage:
    d = _mapping(data)
    link, items, vendors = parse_link_info(d.get("link")), d.get("items"), d.get("vendors")
    if not isinstance(items, list) or len(items) > MAX_ITEMS or not isinstance(vendors, list):
        raise UnexpectedResponse()
    return JobWorkPage(items=tuple(_row(i, link.base) for i in items), total=_count(d, "total"), page=_need(d, "page", int), page_size=_need(d, "page_size", int),
                       pages=_count(d, "pages"), as_of=_need(d, "as_of", str, optional=True), truncated=_need(d, "truncated", bool), figures=parse_figures(d.get("figures")),
                       vendors=tuple(_vendor(v) for v in vendors), link=link)
