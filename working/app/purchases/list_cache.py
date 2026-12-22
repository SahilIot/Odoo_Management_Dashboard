"""The short-lived, in-process cache shared by the receipt lists (NEM delays and GR entries).

An entry is kept per department scope and is dropped as soon as the cached Odoo rows change (``receipt_fingerprint``) or after ``TTL``.
Without Purchase access nothing is loaded or returned.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from fastapi import Request
from sqlalchemy.orm import Session

from app.auth.roles import Department
from app.auth.scope import DepartmentScope
from app.purchases import rules
from app.sync import receipt_cache

TTL = timedelta(seconds=60)
MAX_ENTRIES = 4


@dataclass(frozen=True)
class ReceiptList:
    receipts: tuple
    truncated: bool
    as_of: datetime | None


class ReceiptListCache:
    def __init__(self, load: Callable[[Session, DepartmentScope], ReceiptList]) -> None:
        self._load = load
        self._entries: "OrderedDict[tuple, tuple]" = OrderedDict()
        self._lock = threading.Lock()

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def get(self, session: Session, scope: DepartmentScope, now: datetime) -> ReceiptList:
        if not scope.allows(Department.PURCHASE):                         # fail closed
            return ReceiptList((), False, None)
        now = rules.as_utc(now)
        key = tuple(sorted(d.value for d in scope.departments))
        fingerprint = receipt_cache.receipt_fingerprint(session, scope)
        with self._lock:
            hit = self._entries.get(key)
            if hit is not None and hit[0] == fingerprint and timedelta(0) <= now - hit[1] < TTL:
                self._entries.move_to_end(key)
                return hit[2]
            result = self._load(session, scope)
            self._entries[key] = (fingerprint, now, result)
            self._entries.move_to_end(key)
            while len(self._entries) > MAX_ENTRIES:
                self._entries.popitem(last=False)
            return result


_CREATE = threading.Lock()


def app_cache(request: Request, name: str, load: Callable[[Session, DepartmentScope], ReceiptList]) -> ReceiptListCache:
    """The application's one cache called ``name``, created on first use."""
    state = request.app.state
    cache = getattr(state, name, None)
    if cache is None:
        with _CREATE:
            cache = getattr(state, name, None)
            if cache is None:
                cache = ReceiptListCache(load)
                setattr(state, name, cache)
    return cache
