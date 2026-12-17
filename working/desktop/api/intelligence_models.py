"""Typed, validated views of the Stage 6A Purchase Intelligence JSON (``/purchases/intelligence/*``).

Field names are exactly those of the backend response models (app/api/purchase_intelligence.py). Anything missing or of
the wrong type is an ``UnexpectedResponse`` (the page then shows an error, never guessed data). Nothing here invents a
value: every field the UI shows comes from one of these dataclasses. ``provenance`` is kept as the server sent it.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from desktop.api.errors import UnexpectedResponse
from desktop.api.models import _mapping, _need
from desktop.api.purchase_models import _count, _is_id, _name, validate_record_link

SOURCES = ("Odoo source", "Calculated", "Estimated", "Unavailable")
RULES = ("expected_date_passed", "approval_over_7_days", "rfq_over_14_days", "missing_buyer", "missing_expected_date")
MAX_ITEMS = 200


def _list(data, key: str, limit: int = MAX_ITEMS) -> list:
    items = data.get(key)
    if not isinstance(items, list) or len(items) > limit:
        raise UnexpectedResponse()
    return items


def _opt_int(d, key: str) -> int | None:
    value = _need(d, key, int, optional=True)
    return value


def _source(d, key: str) -> str:
    value = _need(d, key, str)
    if value not in SOURCES:
        raise UnexpectedResponse()
    return value


# ---- common -----------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Meta:
    as_of: str | None
    timezone: str
    business_today: str
    data_source: str
    from_cache: bool
    cache_state: str                  # fresh | hit | stale
    stale: bool
    stale_reason: str | None
    loaded_at: str | None
    age_seconds: int
    sync_state: str
    complete: bool
    incomplete_reasons: tuple[str, ...]
    truncated: bool
    record_limit: int


@dataclass(frozen=True)
class Unavailable:
    item: str
    reason: str


def parse_meta(data: Any) -> Meta:
    d = _mapping(data)
    cache = _mapping(d.get("cache"))
    state = _need(cache, "state", str)
    if state not in ("fresh", "hit", "stale"):
        raise UnexpectedResponse()
    reasons = _list(d, "incomplete_reasons", 20)
    if not all(isinstance(r, str) and len(r) < 80 for r in reasons):
        raise UnexpectedResponse()
    return Meta(_need(d, "as_of", str, optional=True), _need(d, "timezone", str), _need(d, "business_today", str),
                _need(d, "data_source", str), _need(d, "from_cache", bool), state, _need(cache, "stale", bool),
                _need(cache, "stale_reason", str, optional=True), _need(cache, "loaded_at", str, optional=True),
                _count(cache, "age_seconds"), _need(d, "sync_state", str), _need(d, "complete", bool), tuple(reasons),
                _need(d, "truncated", bool), _count(d, "record_limit"))


def _provenance(d) -> dict[str, str]:
    p = _mapping(d.get("provenance"))
    if len(p) > 60 or not all(isinstance(k, str) and isinstance(v, str) for k, v in p.items()):
        raise UnexpectedResponse()
    return dict(p)


def _unavailable(d) -> tuple[Unavailable, ...]:
    return tuple(Unavailable(_need(_mapping(u), "item", str), _need(_mapping(u), "reason", str)) for u in _list(d, "unavailable", 30))


@dataclass(frozen=True)
class Ageing:
    bucket: str
    min_days: int
    max_days: int | None
    count: int


def _ageing(d) -> tuple[Ageing, ...]:
    return tuple(Ageing(_need(_mapping(a), "bucket", str), _count(_mapping(a), "min_days"), _opt_int(_mapping(a), "max_days"),
                        _count(_mapping(a), "count")) for a in _list(d, "ageing", 20))


@dataclass(frozen=True)
class Money:
    currency_id: int | None
    currency: str
    orders: int
    total: str
    orders_without_amount: int


def _money(m) -> Money:
    m = _mapping(m)
    return Money(_opt_int(m, "currency_id"), _need(m, "currency", str), _count(m, "orders"), _need(m, "total", str),
                 _count(m, "orders_without_amount"))


# ---- overview ---------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class StateCount:
    state: str | None
    label: str
    group: str
    is_open: bool
    count: int


@dataclass(frozen=True)
class CurrencyTotals:
    currency_id: int | None
    currency: str
    confirmed_orders: int
    confirmed_total: str
    open_confirmed_orders: int
    open_confirmed_total: str
    expected_date_passed_orders: int
    expected_date_passed_total: str
    without_amount: int                 # orders counted but with no amount, across the three groups


@dataclass(frozen=True)
class Overview:
    meta: Meta
    provenance: dict
    unavailable: tuple[Unavailable, ...]
    total: int
    by_state: tuple[StateCount, ...]
    open: int
    open_confirmed: int
    unassigned_all: int
    unassigned_open: int
    missing_all: int
    missing_open: int
    missing_confirmed_open: int
    passed_label: str
    passed_count: int
    passed_max_days: int
    passed_note: str
    ageing: tuple[Ageing, ...]
    currency_totals: tuple[CurrencyTotals, ...]


def parse_overview(data: Any) -> Overview:
    d = _mapping(data)
    states = tuple(StateCount(_need(_mapping(s), "state", str, optional=True), _need(_mapping(s), "label", str),
                              _need(_mapping(s), "group", str), _need(_mapping(s), "is_open", bool), _count(_mapping(s), "count"))
                   for s in _list(d, "by_state", 40))
    un, miss, passed = _mapping(d.get("unassigned_buyer")), _mapping(d.get("missing_expected_date")), _mapping(d.get("expected_date_passed"))
    if _source(passed, "receipt_status") != "Unavailable":
        raise UnexpectedResponse()
    totals = []
    for c in _list(d, "currency_totals", 100):
        c = _mapping(c)
        totals.append(CurrencyTotals(
            _opt_int(c, "currency_id"), _need(c, "currency", str), _count(c, "confirmed_orders"), _need(c, "confirmed_total", str),
            _count(c, "open_confirmed_orders"), _need(c, "open_confirmed_total", str), _count(c, "expected_date_passed_orders"),
            _need(c, "expected_date_passed_total", str),
            sum(_count(c, k) for k in ("confirmed_orders_without_amount", "open_confirmed_orders_without_amount",
                                       "expected_date_passed_orders_without_amount"))))
    return Overview(parse_meta(d.get("meta")), _provenance(d), _unavailable(d), _count(d, "total"), states, _count(d, "open"),
                    _count(d, "open_confirmed"), _count(un, "all"), _count(un, "open"), _count(miss, "all"), _count(miss, "open"),
                    _count(miss, "confirmed_open"), _need(passed, "label", str), _count(passed, "count"), _count(passed, "max_days"),
                    _need(passed, "note", str), _ageing(d), tuple(totals))


# ---- one order, as the late and follow-up lists show it --------------------------------------------------------------------
@dataclass(frozen=True)
class Reason:
    rule: str
    basis: str
    days: int | None
    text: str


@dataclass(frozen=True)
class IntelOrder:
    id: int
    number: str | None
    supplier: str | None
    supplier_id: int | None
    buyer: str | None
    state: str | None
    state_label: str
    order_date: str | None
    expected_arrival: str | None
    expected_date: str | None
    amount_total: str | None
    currency: str | None
    last_updated: str | None
    link: str | None                         # validated by the caller; None disables "Open in Odoo"
    days_elapsed: int | None = None          # late list only (Calculated)
    reasons: tuple[Reason, ...] = ()         # follow-up list only
    buyer_note: str | None = None
    supplier_contact: str | None = None


def _ref_id(d, key: str) -> int | None:
    ref = d.get(key)
    return None if ref is None else _need(_mapping(ref), "id", int)


def parse_order(data: Any, validate_link: Callable[[Any, int], str | None]) -> IntelOrder:
    d = _mapping(data)
    rid = _need(d, "id", int)
    if not _is_id(rid):
        raise UnexpectedResponse()
    days = _need(d, "days_elapsed", int, optional=True) if "days_elapsed" in d else None
    reasons: tuple[Reason, ...] = ()
    note = contact = None
    if "reasons" in d:
        reasons = tuple(Reason(_need(_mapping(r), "rule", str), _source(_mapping(r), "basis"), _opt_int(_mapping(r), "days"),
                               _need(_mapping(r), "text", str)) for r in _list(d, "reasons", 10))
        who = _mapping(d.get("who_to_contact"))
        note, contact = _need(who, "buyer_note", str, optional=True), _need(who, "supplier_contact", str)
        if _name(who, "buyer") != _name(d, "buyer") or _name(who, "supplier") != _name(d, "supplier"):
            raise UnexpectedResponse()
    return IntelOrder(rid, _need(d, "number", str, optional=True), _name(d, "supplier"), _ref_id(d, "supplier"), _name(d, "buyer"),
                      _need(d, "state", str, optional=True), _need(d, "state_label", str), _need(d, "order_date", str, optional=True),
                      _need(d, "expected_arrival", str, optional=True), _need(d, "expected_date", str, optional=True),
                      _need(d, "amount_total", str, optional=True), _name(d, "currency"), _need(d, "last_updated", str, optional=True),
                      validate_link(d.get("record_url"), rid), days, reasons, note, contact)


@dataclass(frozen=True)
class Page:
    total: int
    page: int
    page_size: int
    pages: int


def _page(d) -> Page:
    return Page(_count(d, "total"), _need(d, "page", int), _need(d, "page_size", int), _count(d, "pages"))


# ---- late -------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class LateListing:
    meta: Meta
    provenance: dict
    unavailable: tuple[Unavailable, ...]
    label: str
    note: str
    page: Page
    max_days: int
    items: tuple[IntelOrder, ...]
    ageing: tuple[Ageing, ...]
    currency_totals: tuple[Money, ...]


def parse_late(data: Any, validate_link) -> LateListing:
    d = _mapping(data)
    return LateListing(parse_meta(d.get("meta")), _provenance(d), _unavailable(d), _need(d, "label", str), _need(d, "note", str),
                       _page(d), _count(d, "max_days"), tuple(parse_order(i, validate_link) for i in _list(d, "items", 100)),
                       _ageing(d), tuple(_money(m) for m in _list(d, "currency_totals", 100)))


# ---- suppliers --------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class SupplierRow:
    rank: int
    supplier_id: int | None
    name: str | None
    open_orders: int
    confirmed_open_orders: int
    draft_orders: int
    pending_approval_orders: int
    expected_date_passed_orders: int
    currency_totals: tuple[Money, ...]


@dataclass(frozen=True)
class SuppliersListing:
    meta: Meta
    provenance: dict
    unavailable: tuple[Unavailable, ...]
    open_orders: int
    total_suppliers: int
    open_orders_without_supplier: int
    page: Page
    items: tuple[SupplierRow, ...]


def parse_suppliers(data: Any) -> SuppliersListing:
    d = _mapping(data)
    rows = []
    for r in _list(d, "items", 100):
        r = _mapping(r)
        rows.append(SupplierRow(_count(r, "rank"), _ref_id(r, "supplier"), _name(r, "supplier"), _count(r, "open_orders"),
                                _count(r, "confirmed_open_orders"), _count(r, "draft_orders"), _count(r, "pending_approval_orders"),
                                _count(r, "expected_date_passed_orders"), tuple(_money(m) for m in _list(r, "currency_totals", 100))))
    pages = _count(d, "pages")
    return SuppliersListing(parse_meta(d.get("meta")), _provenance(d), _unavailable(d), _count(d, "open_orders"),
                            _count(d, "total_suppliers"), _count(d, "open_orders_without_supplier"),
                            Page(_count(d, "total_groups"), _need(d, "page", int), _need(d, "page_size", int), pages), tuple(rows))


# ---- follow-up --------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class FollowUpListing:
    meta: Meta
    provenance: dict
    unavailable: tuple[Unavailable, ...]
    page: Page
    rule_counts: dict
    not_assessable: dict
    approval_days: int
    rfq_days: int
    age_note: str
    items: tuple[IntelOrder, ...]


def _counts(d, key: str) -> dict:
    c = _mapping(d.get(key))
    if len(c) > 20 or not all(isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and v >= 0 for k, v in c.items()):
        raise UnexpectedResponse()
    return dict(c)


def parse_follow_up(data: Any, validate_link) -> FollowUpListing:
    d = _mapping(data)
    th = _mapping(d.get("thresholds"))
    return FollowUpListing(parse_meta(d.get("meta")), _provenance(d), _unavailable(d), _page(d), _counts(d, "rule_counts"),
                           _counts(d, "not_assessable"), _count(th, "approval_days"), _count(th, "rfq_days"),
                           _need(d, "age_note", str), tuple(parse_order(i, validate_link) for i in _list(d, "items", 100)))


@dataclass(frozen=True)
class FollowUpPerson:
    buyer_id: int | None
    buyer: str | None                  # None = orders with no responsible buyer
    buyer_note: str | None
    orders: int
    rule_counts: dict
    oldest_days: int | None
    suppliers: int
    contact_details: str               # "Unavailable": the approved data holds names only


@dataclass(frozen=True)
class FollowUpPeople:
    meta: Meta
    provenance: dict
    unavailable: tuple[Unavailable, ...]
    page: Page
    orders_needing_follow_up: int
    approval_days: int
    rfq_days: int
    age_note: str
    items: tuple[FollowUpPerson, ...]


def parse_follow_up_people(data: Any) -> FollowUpPeople:
    d = _mapping(data)
    th = _mapping(d.get("thresholds"))
    rows = []
    for r in _list(d, "items", 100):
        r = _mapping(r)
        rows.append(FollowUpPerson(_ref_id(r, "buyer"), _name(r, "buyer"), _need(r, "buyer_note", str, optional=True), _count(r, "orders"),
                                   _counts(r, "rule_counts"), _opt_int(r, "oldest_days"), _count(r, "suppliers"),
                                   _source(r, "contact_details")))
    page = Page(_count(d, "total"), _need(d, "page", int), _need(d, "page_size", int), _count(d, "pages"))
    return FollowUpPeople(parse_meta(d.get("meta")), _provenance(d), _unavailable(d), page, _count(d, "orders_needing_follow_up"),
                          _count(th, "approval_days"), _count(th, "rfq_days"), _need(d, "age_note", str), tuple(rows))


def link_validator(base: str | None) -> Callable[[Any, int], str | None]:
    """A checker that accepts a record link only if it is exactly the purchase form link on the backend-reported web base."""
    return lambda url, record_id: validate_record_link(url, record_id, base)
