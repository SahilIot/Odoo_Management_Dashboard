
from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy.orm import Session

from app.auth.roles import Department
from app.auth.scope import DepartmentScope
from app.purchases import rules
from app.purchases.receipts import _text
from app.sync import receipt_cache
from app.sync.approved_fields import GR_OPERATION_TYPE

MIN_AGE = timedelta(hours=72)
PENDING_STATES = ("draft", "waiting", "confirmed", "assigned")
TTL = timedelta(seconds=60)
MAX_ENTRIES = 4


def is_gr_type(picking_type: tuple[int, str] | None) -> bool:
    """Odoo shows an operation type as "Company: Name"; the NAME after the last ': ' must be exactly the GR type (case-insensitive)."""
    return picking_type is not None and picking_type[1].rsplit(": ", 1)[-1].strip().casefold() == GR_OPERATION_TYPE.casefold()


def utc(now: datetime) -> datetime:
    return now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)


@dataclass(frozen=True)
class GrEntry:
    id: int
    number: str | None
    state: str
    created: datetime
    purchase: tuple[int, str] | None
    supplier: tuple[int, str] | None
    source: tuple[int, str] | None
    destination: tuple[int, str] | None


def to_gr(row) -> GrEntry | None:
    """A cached stock.picking row -> GrEntry, or None unless it is a PENDING entry of the GR type with a readable creation date."""
    if not rules.valid_record_id(row.odoo_id):
        return None
    d = row.data if isinstance(row.data, dict) else {}
    state, created = d.get("state"), rules.parse_odoo_datetime(d.get("create_date"))
    if state not in PENDING_STATES or created is None or not is_gr_type(rules.relation_pair(d.get("picking_type_id"))):
        return None
    return GrEntry(id=row.odoo_id, number=_text(d.get("name")), state=state, created=created, purchase=rules.relation_pair(d.get("purchase_id")),
                   supplier=rules.relation_pair(d.get("partner_id")), source=rules.relation_pair(d.get("location_id")),
                   destination=rules.relation_pair(d.get("location_dest_id")))


def age_of(r: GrEntry, now: datetime) -> timedelta:
    return utc(now) - r.created


@dataclass(frozen=True)
class Candidates:
    receipts: tuple
    truncated: bool
    as_of: datetime | None


@dataclass(frozen=True)
class GrPage:
    items: tuple
    total: int
    truncated: bool
    as_of: datetime | None


def load(session: Session, scope: DepartmentScope) -> Candidates:
    rows, cut = receipt_cache.stream_rows(session, scope, receipt_cache.PICKING, receipt_cache.MAX_PICKINGS)
    found = [g for g in (to_gr(r) for r in rows) if g is not None]
    found.sort(key=lambda r: (r.created, r.id))                                  # oldest first, then by id
    return Candidates(tuple(found), cut, receipt_cache.receipt_as_of(session, scope))


class GrCache:
    def __init__(self) -> None:
        self._entries: "OrderedDict[tuple, tuple]" = OrderedDict()
        self._lock = threading.Lock()

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def get(self, session: Session, scope: DepartmentScope, now: datetime) -> Candidates:
        if not scope.allows(Department.PURCHASE):                         # fail closed
            return Candidates((), False, None)
        now = utc(now)
        key = tuple(sorted(d.value for d in scope.departments))
        fingerprint = receipt_cache.receipt_fingerprint(session, scope)
        with self._lock:
            hit = self._entries.get(key)
            if hit is not None and hit[0] == fingerprint and timedelta(0) <= now - hit[1] < TTL:
                self._entries.move_to_end(key)
                return hit[2]
            result = load(session, scope)
            self._entries[key] = (fingerprint, now, result)
            self._entries.move_to_end(key)
            while len(self._entries) > MAX_ENTRIES:
                self._entries.popitem(last=False)
            return result


_CREATE = threading.Lock()


def get_gr_cache(request: Request) -> GrCache:
    state = request.app.state
    cache = getattr(state, "purchase_gr_cache", None)
    if cache is None:
        with _CREATE:
            cache = getattr(state, "purchase_gr_cache", None)
            if cache is None:
                cache = state.purchase_gr_cache = GrCache()
    return cache


def listing(cache: GrCache, session: Session, scope: DepartmentScope, now: datetime, page: int, page_size: int) -> GrPage:
    found = cache.get(session, scope, now)
    eligible = [r for r in found.receipts if age_of(r, now) >= MIN_AGE]
    start = (page - 1) * page_size
    return GrPage(tuple(eligible[start:start + page_size]), len(eligible), found.truncated, found.as_of)
