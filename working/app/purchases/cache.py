"""Shared, scope-keyed cache of the parsed Purchase Orders (in memory, per application instance).

Why: every Purchase request used to load and parse the whole cached set (about 1.5 s for 20,000 orders) and one page
refresh makes several requests. Now the first request loads them once and later requests reuse the result.

Safety rules
* The key is the caller's exact department scope. A scope without Purchase never reaches the database or the cache.
* Every request first reads a cheap fingerprint (three small queries: an aggregate over the cached rows and the latest
  sync attempt / success). A changed fingerprint (a sync wrote rows, a new run started or finished, the record limit
  changed) or an entry older than ``TTL`` forces a reload, so a successful sync is visible on the next request.
* A failed database read never returns an old result silently. Callers that opt in (``allow_stale``) receive the previous
  entry for at most ``MAX_STALE`` and the snapshot says so (``stale`` and a reason). Other callers get the original error.
* Snapshots are immutable tuples; nothing here writes to the database or contacts Odoo.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.roles import Department
from app.auth.scope import DepartmentScope
from app.purchases import service
from app.sync import purchase_cache

TTL = timedelta(seconds=60)           # longest an entry is reused without a reload
MAX_STALE = timedelta(minutes=10)     # longest an old entry may be served after a failed database read
MAX_ENTRIES = 4                       # distinct scopes kept at once (least recently used is dropped)

CACHE_FRESH, CACHE_HIT, CACHE_STALE = "fresh", "hit", "stale"
STALE_DB_ERROR = "database_unavailable"
EMPTY_SYNC = {"state": "never_synced", "latest_attempt": None, "last_success": None, "stale_after_seconds": 0}


@dataclass(frozen=True)
class Snapshot:
    orders: tuple
    truncated: bool
    record_limit: int
    as_of: datetime | None
    loaded_at: datetime | None
    sync: dict
    cache_state: str                  # fresh (just loaded) | hit (reused) | stale (database failed, old data served)
    stale_reason: str | None = None
    age_seconds: int = 0

    @property
    def stale(self) -> bool:
        return self.cache_state == CACHE_STALE


@dataclass(frozen=True)
class _Entry:
    orders: tuple
    truncated: bool
    record_limit: int
    as_of: datetime | None
    fingerprint: tuple
    loaded_at: datetime
    sync: dict


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class OrderCache:
    def __init__(self) -> None:
        self._entries: "OrderedDict[tuple, _Entry]" = OrderedDict()
        self._lock = threading.Lock()

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    @staticmethod
    def _key(scope: DepartmentScope) -> tuple:
        return tuple(sorted(d.value for d in scope.departments))

    @staticmethod
    def _empty(now: datetime) -> Snapshot:
        return Snapshot(orders=(), truncated=False, record_limit=purchase_cache.MAX_ORDERS, as_of=None, loaded_at=None,
                        sync=dict(EMPTY_SYNC), cache_state=CACHE_FRESH)

    def get(self, session: Session, scope: DepartmentScope, now: datetime, *, allow_stale: bool = False) -> Snapshot:
        if not scope.allows(Department.PURCHASE):
            return self._empty(now)                           # fail closed: nothing is read or stored
        key = self._key(scope)
        now = _utc(now)
        try:
            fingerprint = (purchase_cache.purchase_fingerprint(session, scope), purchase_cache.MAX_ORDERS)
            latest, success = purchase_cache.purchase_sync_runs(session, scope)
            sync = service.sync_status_from_runs(latest, success, now)
            fingerprint += (sync["latest_attempt"] and (sync["latest_attempt"]["status"], sync["latest_attempt"]["finished_at"],
                                                        sync["latest_attempt"]["records_seen"]),
                            sync["last_success"] and sync["last_success"]["finished_at"])
            with self._lock:
                entry = self._entries.get(key)
                if entry is not None and self._usable(entry, fingerprint, now):
                    self._entries.move_to_end(key)
                    return self._snapshot(entry, CACHE_HIT, now, sync=sync)
                orders, truncated = service.load_orders_flagged(session, scope)
                entry = _Entry(orders=tuple(orders), truncated=truncated, record_limit=purchase_cache.MAX_ORDERS,
                               as_of=purchase_cache.purchase_as_of(session, scope), fingerprint=fingerprint, loaded_at=now,
                               sync=sync)
                self._entries[key] = entry
                self._entries.move_to_end(key)
                while len(self._entries) > MAX_ENTRIES:
                    self._entries.popitem(last=False)
                return self._snapshot(entry, CACHE_FRESH, now, sync=sync)
        except SQLAlchemyError:
            with self._lock:
                old = self._entries.get(key)
            if allow_stale and old is not None and timedelta(0) <= now - old.loaded_at <= MAX_STALE:
                return self._snapshot(old, CACHE_STALE, now, sync=old.sync, reason=STALE_DB_ERROR)
            raise

    @staticmethod
    def _usable(entry: _Entry, fingerprint: tuple, now: datetime) -> bool:
        age = now - entry.loaded_at
        return entry.fingerprint == fingerprint and timedelta(0) <= age < TTL

    @staticmethod
    def _snapshot(entry: _Entry, state: str, now: datetime, *, sync: dict, reason: str | None = None) -> Snapshot:
        age = max(int((now - entry.loaded_at).total_seconds()), 0)
        return Snapshot(orders=entry.orders, truncated=entry.truncated, record_limit=entry.record_limit, as_of=entry.as_of,
                        loaded_at=entry.loaded_at, sync=sync, cache_state=state, stale_reason=reason, age_seconds=age)


_CREATE = threading.Lock()


def get_order_cache(request: Request) -> OrderCache:
    """The cache of this application instance (created on first use; tests and workers never share one)."""
    state = request.app.state
    cache = getattr(state, "purchase_order_cache", None)
    if cache is None:
        with _CREATE:
            cache = getattr(state, "purchase_order_cache", None)
            if cache is None:
                cache = state.purchase_order_cache = OrderCache()
    return cache
