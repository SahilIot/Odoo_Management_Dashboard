"""PO Receipt NEM - Delayed Orders: the simplest possible list.

Every cached incoming receipt of the operation type "PO Receipts NEM" that are Ready (state 'assigned') and whose ACTUAL Odoo Delay Count (``stock.picking.delayed_count``)
is 5 or more (5, 6, 7, 10, 15 ...). No bands, no calculation from dates, no other operation type. Read-only, from the synchronised
cache; nothing here contacts Odoo.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Sequence

from fastapi import Request
from sqlalchemy.orm import Session

from app.auth.roles import Department
from app.auth.scope import DepartmentScope
from app.purchases.receipts import Receipt, to_receipt
from app.sync import receipt_cache

OPERATION_TYPE = "PO Receipts NEM"
REQUIRED_STATE = "assigned"                # Odoo state "assigned" is shown as Ready; every other state is excluded
MIN_DELAY_COUNT = 5                        # "5 or greater": a count of exactly 5 is included
TTL = timedelta(seconds=60)
MAX_ENTRIES = 4


def is_nem_type(picking_type: tuple[int, str] | None) -> bool:
    """Odoo shows an operation type as "Company: Name"; the NAME after the last ': ' must be exactly 'PO Receipts NEM'."""
    if picking_type is None:
        return False
    return picking_type[1].rsplit(": ", 1)[-1].strip() == OPERATION_TYPE


def is_listed(r: Receipt) -> bool:
    return r.delay_count >= MIN_DELAY_COUNT and r.state == REQUIRED_STATE and is_nem_type(r.picking_type)


@dataclass(frozen=True)
class NemList:
    receipts: tuple
    truncated: bool
    as_of: datetime | None


def load(session: Session, scope: DepartmentScope) -> NemList:
    rows, cut = receipt_cache.stream_rows(session, scope, receipt_cache.PICKING, receipt_cache.MAX_PICKINGS)
    found = [rc for rc in (to_receipt(r) for r in rows) if rc is not None and is_listed(rc)]
    found.sort(key=lambda r: (-r.delay_count, r.id))
    return NemList(tuple(found), cut, receipt_cache.receipt_as_of(session, scope))


class NemCache:
    def __init__(self) -> None:
        self._entries: "OrderedDict[tuple, tuple]" = OrderedDict()
        self._lock = threading.Lock()

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def get(self, session: Session, scope: DepartmentScope, now: datetime) -> NemList:
        if not scope.allows(Department.PURCHASE):                         # fail closed
            return NemList((), False, None)
        now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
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


def get_nem_cache(request: Request) -> NemCache:
    state = request.app.state
    cache = getattr(state, "purchase_nem_cache", None)
    if cache is None:
        with _CREATE:
            cache = getattr(state, "purchase_nem_cache", None)
            if cache is None:
                cache = state.purchase_nem_cache = NemCache()
    return cache


def page_of(items: Sequence[Receipt], page: int, page_size: int) -> list[Receipt]:
    start = (page - 1) * page_size
    return list(items[start:start + page_size])
