"""Typed, validated views of the Purchase dashboard JSON, plus the record-link check.

The backend builds each record link; this module re-checks it before the desktop will open it: same scheme and
host as the configured web address the backend reports, the exact ``/web`` path, no query, no credentials, and a
fragment that names the same positive integer id and the fixed purchase model. Anything else is dropped.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from desktop.api.errors import UnexpectedResponse
from desktop.api.models import _mapping, _need

PURCHASE_MODEL = "purchase.order"
RECEIPT_MODEL = "stock.picking"
LINKABLE_MODELS = (PURCHASE_MODEL, RECEIPT_MODEL)       # the only record types the desktop will ever open in the source system
MAX_ID = 2_147_483_647
LINK_UNAVAILABLE_TEXT = "This link could not be verified, so it is disabled."


def _is_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_ID


def validate_record_link(url: Any, record_id: Any, base: Any, model: str = PURCHASE_MODEL) -> str | None:
    """The URL if it is exactly the form link of ``model`` (default: purchase.order) for ``record_id`` on ``base``; otherwise None."""
    if model not in LINKABLE_MODELS:
        return None
    if not (isinstance(url, str) and isinstance(base, str) and _is_id(record_id)) or len(url) > 400 or len(base) > 200:
        return None
    if any(ch.isspace() or ord(ch) < 33 or ord(ch) > 126 for ch in url + base):
        return None
    try:
        link, root = urlsplit(url), urlsplit(base)
        link_port, root_port = link.port, root.port
    except ValueError:
        return None
    if root.scheme not in ("http", "https") or not root.hostname or root.path not in ("", "/") or root.query or root.fragment:
        return None
    if root.username is not None or link.username is not None or "@" in link.netloc or "@" in root.netloc:
        return None
    if (link.scheme, (link.hostname or "").lower(), link_port) != (root.scheme, root.hostname.lower(), root_port):
        return None
    if link.path != "/web" or link.query != "" or link.fragment != f"id={record_id}&model={model}&view_type=form":
        return None
    return url


@dataclass(frozen=True)
class LinkInfo:
    configured: bool
    base: str | None
    message: str | None


@dataclass(frozen=True)
class CurrencyTotal:
    currency: str
    confirmed_orders: int
    confirmed_total: str


@dataclass(frozen=True)
class PurchaseSummary:
    total: int
    draft: int
    pending_approval: int
    confirmed: int
    cancelled: int
    other: int
    open: int
    closed: int
    unassigned: int
    confirmed_value: tuple[CurrencyTotal, ...]
    data_as_of: str | None
    link: LinkInfo
    truncated: bool = False            # older servers do not send it: treated as "not truncated"
    record_limit: int = 0


@dataclass(frozen=True)
class PurchaseRow:
    id: int
    number: str | None
    supplier: str | None
    order_date: str | None
    expected_arrival: str | None
    responsible: str | None
    unassigned: bool
    state_label: str
    group: str
    is_open: bool
    amount_total: str | None
    currency: str | None
    last_updated: str | None
    link: str | None                   # already validated; None means "disabled"


@dataclass(frozen=True)
class PurchaseListing:
    items: tuple[PurchaseRow, ...]
    total: int
    page: int
    page_size: int
    pages: int
    link: LinkInfo
    truncated: bool = False
    record_limit: int = 0


@dataclass(frozen=True)
class PurchaseOptions:
    suppliers: tuple[tuple[int, str], ...]
    users: tuple[tuple[int, str], ...]


def _count(d, key: str) -> int:
    value = _need(d, key, int)
    if value < 0:
        raise UnexpectedResponse()
    return value


def _truncation(d) -> tuple[bool, int]:
    """(truncated, record_limit). Both are optional (older servers); a wrong type is an unexpected response."""
    truncated = d.get("truncated")
    limit = d.get("record_limit")
    if truncated is None and limit is None:
        return False, 0
    if truncated is not None and not isinstance(truncated, bool):
        raise UnexpectedResponse()
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 0):
        raise UnexpectedResponse()
    return bool(truncated), limit or 0


def _name(d, key: str) -> str | None:
    ref = d.get(key)
    if ref is None:
        return None
    ref = _mapping(ref)
    _need(ref, "id", int)
    return _need(ref, "name", str)


def parse_link_info(data: Any) -> LinkInfo:
    d = _mapping(data)
    return LinkInfo(_need(d, "configured", bool), _need(d, "base", str, optional=True), _need(d, "message", str, optional=True))


def parse_summary(data: Any) -> PurchaseSummary:
    d = _mapping(data)
    values = d.get("confirmed_value_by_currency")
    if not isinstance(values, list) or len(values) > 100:
        raise UnexpectedResponse()
    totals = tuple(CurrencyTotal(_need(_mapping(v), "currency", str), _count(_mapping(v), "confirmed_orders"),
                                 _need(_mapping(v), "confirmed_total", str)) for v in values)
    return PurchaseSummary(*(_count(d, k) for k in ("total", "draft", "pending_approval", "confirmed", "cancelled", "other",
                                                      "open", "closed", "unassigned")),
                           confirmed_value=totals, data_as_of=_need(d, "data_as_of", str, optional=True),
                           link=parse_link_info(d.get("link")), **dict(zip(("truncated", "record_limit"), _truncation(d))))


def parse_row(data: Any, base: str | None) -> PurchaseRow:
    d = _mapping(data)
    record_id = _need(d, "id", int)
    if not _is_id(record_id):
        raise UnexpectedResponse()
    return PurchaseRow(
        id=record_id, number=_need(d, "number", str, optional=True), supplier=_name(d, "supplier"),
        order_date=_need(d, "order_date", str, optional=True), expected_arrival=_need(d, "expected_arrival", str, optional=True),
        responsible=_name(d, "responsible"), unassigned=_need(d, "unassigned", bool), state_label=_need(d, "state_label", str),
        group=_need(d, "group", str), is_open=_need(d, "is_open", bool), amount_total=_need(d, "amount_total", str, optional=True),
        currency=_name(d, "currency"), last_updated=_need(d, "last_updated", str, optional=True),
        link=validate_record_link(d.get("record_url"), record_id, base))


def parse_listing(data: Any) -> PurchaseListing:
    d = _mapping(data)
    link = parse_link_info(d.get("link"))
    items = d.get("items")
    if not isinstance(items, list) or len(items) > 200:
        raise UnexpectedResponse()
    return PurchaseListing(tuple(parse_row(i, link.base) for i in items), _count(d, "total"), _need(d, "page", int),
                           _need(d, "page_size", int), _count(d, "pages"), link,
                           **dict(zip(("truncated", "record_limit"), _truncation(d))))


def parse_options(data: Any) -> PurchaseOptions:
    d = _mapping(data)

    def pairs(key: str) -> tuple[tuple[int, str], ...]:
        items = d.get(key)
        if not isinstance(items, list) or len(items) > 1000:
            raise UnexpectedResponse()
        return tuple((_need(_mapping(i), "id", int), _need(_mapping(i), "name", str)) for i in items)

    return PurchaseOptions(pairs("suppliers"), pairs("users"))


SYNC_STATES = ("never_synced", "running", "success", "partial", "failed", "interrupted")


@dataclass(frozen=True)
class SyncAttempt:
    status: str
    mode: str | None
    started_at: str | None
    finished_at: str | None
    records_seen: int
    error_code: str | None


@dataclass(frozen=True)
class SyncSuccess:
    mode: str | None
    started_at: str | None
    finished_at: str | None
    records_seen: int


@dataclass(frozen=True)
class PurchaseSyncStatus:
    state: str
    latest_attempt: SyncAttempt | None
    last_success: SyncSuccess | None
    stale_after_seconds: int


def _opt_text(d, key: str) -> str | None:
    value = _need(d, key, str, optional=True)
    if value is not None and len(value) > 64:
        raise UnexpectedResponse()
    return value


def parse_sync_status(data: Any) -> PurchaseSyncStatus:
    """Strict: an unknown state or a wrongly typed field is an unexpected response (the page then shows no status)."""
    d = _mapping(data)
    state = _need(d, "state", str)
    if state not in SYNC_STATES:
        raise UnexpectedResponse()
    attempt = d.get("latest_attempt")
    success = d.get("last_success")
    latest = None
    if attempt is not None:
        a = _mapping(attempt)
        latest = SyncAttempt(_need(a, "status", str), _opt_text(a, "mode"), _opt_text(a, "started_at"), _opt_text(a, "finished_at"),
                             _count(a, "records_seen"), _opt_text(a, "error_code"))
    last_ok = None
    if success is not None:
        o = _mapping(success)
        last_ok = SyncSuccess(_opt_text(o, "mode"), _opt_text(o, "started_at"), _opt_text(o, "finished_at"), _count(o, "records_seen"))
    if (state == "never_synced") != (latest is None):
        raise UnexpectedResponse()
    return PurchaseSyncStatus(state, latest, last_ok, _count(d, "stale_after_seconds"))
