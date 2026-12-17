"""Delayed Goods Receipts: incoming receipts whose ACTUAL Odoo Delay Count (``stock.picking.delayed_count``) is above 5.

Rules (owner decisions):
* The Delay Count is the number Odoo stores. It is never calculated, estimated or replaced from dates.
* Only incoming operations (``picking_type_code = 'incoming'``) are receipts. Anything else that reached the cache (an internal
  transfer, a delivery) is ignored, as is a row whose Delay Count is missing or not a whole number.
* Alert bands are exclusive in the counts: 6-10 Delayed, 11-15 Highly Delayed, 16 and more Critically Delayed.
* Remaining quantity is CALCULATED here as ``max(0, ordered - received)`` per stock move, in that move's own unit. Quantities of
  different units are never added together and nothing is converted.
* Everything comes from the cache; nothing in this module contacts Odoo or writes anything.
"""
from __future__ import annotations

import threading
from collections import OrderedDict, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Iterable, Sequence

from fastapi import Request
from sqlalchemy.orm import Session

from app.auth.roles import Department
from app.auth.scope import DepartmentScope
from app.purchases import rules
from app.purchases.service import sync_status_from_runs
from app.sync import receipt_cache

THRESHOLD_DELAYED, THRESHOLD_HIGH, THRESHOLD_CRITICAL = 5, 10, 15
MIN_DELAY_CHOICES = (THRESHOLD_DELAYED, THRESHOLD_HIGH, THRESHOLD_CRITICAL)
LEVEL_DELAYED, LEVEL_HIGH, LEVEL_CRITICAL = "delayed", "highly_delayed", "critically_delayed"
LEVELS = (LEVEL_DELAYED, LEVEL_HIGH, LEVEL_CRITICAL)
LEVEL_LABELS = {LEVEL_DELAYED: "Delayed", LEVEL_HIGH: "Highly Delayed", LEVEL_CRITICAL: "Critically Delayed"}

STATE_LABELS = {"draft": "Draft", "waiting": "Waiting Another Operation", "confirmed": "Waiting", "assigned": "Ready",
                "done": "Done", "cancel": "Cancelled"}
OPEN_STATES = frozenset({"waiting", "confirmed", "assigned"})      # actionable: Waiting Another Operation, Waiting, Ready (Draft is NOT open)
VIEWS = ("open", "all")                                              # the default view shows open receipts only; "all" adds closed ones
GROUP_LABELS = {"open": "Open", "completed": "Completed", "cancelled": "Cancelled", "draft": "Draft", "other": "Other"}
STATE_NAMES = tuple(STATE_LABELS)
MAX_NAME = 128
MAX_OPTIONS = 500
MAX_COUNT = 100_000_000        # a Delay Count above this is treated as invalid data, not displayed

QTY_NOTE = ("Ordered = Demand (stock.move.product_uom_qty). Received = Quantity (stock.move.quantity), shown only once the receipt "
            "is Done: on a receipt that is not Done, Odoo's Quantity is the prepared amount, not goods that have arrived, so it shows "
            "'Not received yet' and the whole demand remains. Remaining is CALCULATED here (Done: max(0, ordered - received); not Done: "
            "the full demand), per product and in the product's own unit; it is not an Odoo field.")
NOT_RECEIVED_YET = "not_received_yet"
RECEIVED, UNKNOWN = "received", "unknown"
DELAY_NOTE = "Delay Count is the number stored by Odoo (stock.picking.delayed_count). It is not calculated from dates."


def alert_level(count: int | None) -> str | None:
    """The single, highest band the count belongs to; None for 5 or less (not an alert) or a missing count."""
    if not isinstance(count, int) or isinstance(count, bool):
        return None
    if count > THRESHOLD_CRITICAL:
        return LEVEL_CRITICAL
    if count > THRESHOLD_HIGH:
        return LEVEL_HIGH
    if count > THRESHOLD_DELAYED:
        return LEVEL_DELAYED
    return None


@dataclass(frozen=True)
class Receipt:
    id: int
    number: str | None
    delay_count: int
    state: str | None
    scheduled: datetime | None
    done: datetime | None
    created: datetime | None
    origin: str | None
    picking_type: tuple[int, str] | None
    supplier: tuple[int, str] | None
    destination: tuple[int, str] | None
    responsible: tuple[int, str] | None
    purchase: tuple[int, str] | None

    @property
    def level(self) -> str:
        return alert_level(self.delay_count) or LEVEL_DELAYED

    @property
    def is_open(self) -> bool:
        return self.state in OPEN_STATES

    @property
    def group(self) -> str:
        """open / completed / cancelled / draft / other: how the receipt is shown and counted."""
        if self.state in OPEN_STATES:
            return "open"
        return {"done": "completed", "cancel": "cancelled", "draft": "draft"}.get(self.state, "other")


@dataclass(frozen=True)
class Move:
    id: int
    product: tuple[int, str] | None
    uom: tuple[int, str] | None
    ordered: Decimal | None
    received: Decimal | None
    purchase_line: tuple[int, str] | None

    def received_status(self, receipt_state: str | None) -> str:
        if receipt_state != "done":
            return NOT_RECEIVED_YET                      # an open receipt: Odoo's Quantity is the prepared amount, not goods received
        return RECEIVED if self.received is not None else UNKNOWN

    def remaining(self, receipt_state: str | None) -> Decimal | None:
        """Done: max(0, demand - quantity). Not done: the whole demand. None if a needed figure is missing."""
        if self.ordered is None:
            return None
        if receipt_state != "done":
            return max(Decimal(0), self.ordered)
        if self.received is None:
            return None
        return max(Decimal(0), self.ordered - self.received)


def _text(value) -> str | None:
    return value[:MAX_NAME] if isinstance(value, str) and value else None


def _qty(value) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        q = Decimal(str(value))
    except InvalidOperation:
        return None
    return q.quantize(Decimal("0.0001")) if q.is_finite() and abs(q) < Decimal("1e12") else None


def to_receipt(row) -> Receipt | None:
    """A cached stock.picking row -> Receipt, or None for anything that is not a countable incoming receipt."""
    if not rules.valid_record_id(row.odoo_id):
        return None
    d = row.data if isinstance(row.data, dict) else {}
    count = d.get("delayed_count")
    if d.get("picking_type_code") != "incoming" or isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= MAX_COUNT:
        return None
    state = d.get("state")
    return Receipt(id=row.odoo_id, number=_text(d.get("name")), delay_count=count, state=state if isinstance(state, str) and state else None,
                   scheduled=rules.parse_odoo_datetime(d.get("scheduled_date")), done=rules.parse_odoo_datetime(d.get("date_done")),
                   created=rules.parse_odoo_datetime(d.get("create_date")), origin=_text(d.get("origin")),
                   picking_type=rules.relation_pair(d.get("picking_type_id")), supplier=rules.relation_pair(d.get("partner_id")),
                   destination=rules.relation_pair(d.get("location_dest_id")), responsible=rules.relation_pair(d.get("user_id")),
                   purchase=rules.relation_pair(d.get("purchase_id")))


def to_move(row) -> tuple[int, Move] | None:
    """A cached stock.move row -> (receipt id, Move); None when it has no valid receipt."""
    if not rules.valid_record_id(row.odoo_id):
        return None
    d = row.data if isinstance(row.data, dict) else {}
    picking = rules.relation_pair(d.get("picking_id"))
    if picking is None:
        return None
    return picking[0], Move(id=row.odoo_id, product=rules.relation_pair(d.get("product_id")), uom=rules.relation_pair(d.get("product_uom")),
                            ordered=_qty(d.get("product_uom_qty")), received=_qty(d.get("quantity")),
                            purchase_line=rules.relation_pair(d.get("purchase_line_id")))


# ---- snapshot and cache -------------------------------------------------------------------------------------------------------
TTL = timedelta(seconds=60)
MAX_ENTRIES = 4


@dataclass(frozen=True)
class ReceiptSnapshot:
    receipts: tuple                      # incoming receipts with Delay Count > 5 only (all that this feature ever shows)
    moves: dict                          # receipt id -> tuple[Move, ...] (only for the receipts above)
    incoming_seen: int                   # incoming receipts cached, any Delay Count
    missing_delay_count: int             # cached picking rows with no usable Delay Count or not incoming (never shown)
    truncated: bool
    as_of: datetime | None
    loaded_at: datetime | None
    sync: dict
    cache_state: str
    age_seconds: int = 0


@dataclass(frozen=True)
class _Entry:
    receipts: tuple
    moves: dict
    incoming_seen: int
    missing: int
    truncated: bool
    as_of: datetime | None
    fingerprint: tuple
    loaded_at: datetime


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def load_snapshot_data(session: Session, scope: DepartmentScope) -> tuple[tuple, dict, int, int, bool]:
    rows, cut1 = receipt_cache.stream_rows(session, scope, receipt_cache.PICKING, receipt_cache.MAX_PICKINGS)
    parsed = [(r, to_receipt(r)) for r in rows]
    incoming = sum(1 for r, rc in parsed if rc is not None)
    missing = len(parsed) - incoming
    delayed = tuple(rc for _, rc in parsed if rc is not None and rc.delay_count > THRESHOLD_DELAYED)
    wanted = {rc.id for rc in delayed}
    by_receipt: dict[int, list[Move]] = defaultdict(list)
    cut2 = False
    if wanted:
        move_rows, cut2 = receipt_cache.stream_rows(session, scope, receipt_cache.MOVE, receipt_cache.MAX_MOVES)
        for r in move_rows:
            pair = to_move(r)
            if pair is not None and pair[0] in wanted:
                by_receipt[pair[0]].append(pair[1])
    moves = {k: tuple(sorted(v, key=lambda m: m.id)) for k, v in by_receipt.items()}
    return delayed, moves, incoming, missing, cut1 or cut2


class ReceiptCache:
    def __init__(self) -> None:
        self._entries: "OrderedDict[tuple, _Entry]" = OrderedDict()
        self._lock = threading.Lock()

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def get(self, session: Session, scope: DepartmentScope, now: datetime) -> ReceiptSnapshot:
        now = _utc(now)
        if not scope.allows(Department.PURCHASE):                 # fail closed: nothing is read or stored
            return ReceiptSnapshot((), {}, 0, 0, False, None, None, sync_status_from_runs(None, None, now), "fresh")
        key = tuple(sorted(d.value for d in scope.departments))
        fingerprint = receipt_cache.receipt_fingerprint(session, scope)
        latest, success = receipt_cache.receipt_sync_runs(session, scope)
        sync = sync_status_from_runs(latest, success, now)
        fingerprint = (fingerprint, sync["latest_attempt"] and (sync["latest_attempt"]["status"], sync["latest_attempt"]["finished_at"],
                                                              sync["latest_attempt"]["records_seen"]),
                       sync["last_success"] and sync["last_success"]["finished_at"])
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and entry.fingerprint == fingerprint and timedelta(0) <= now - entry.loaded_at < TTL:
                self._entries.move_to_end(key)
                return self._snapshot(entry, "hit", now, sync)
            delayed, moves, incoming, missing, truncated = load_snapshot_data(session, scope)
            entry = _Entry(delayed, moves, incoming, missing, truncated, receipt_cache.receipt_as_of(session, scope), fingerprint, now)
            self._entries[key] = entry
            self._entries.move_to_end(key)
            while len(self._entries) > MAX_ENTRIES:
                self._entries.popitem(last=False)
            return self._snapshot(entry, "fresh", now, sync)

    @staticmethod
    def _snapshot(e: _Entry, state: str, now: datetime, sync: dict) -> ReceiptSnapshot:
        return ReceiptSnapshot(e.receipts, e.moves, e.incoming_seen, e.missing, e.truncated, e.as_of, e.loaded_at, sync, state,
                               max(int((now - e.loaded_at).total_seconds()), 0))


_CREATE = threading.Lock()


def get_receipt_cache(request: Request) -> ReceiptCache:
    state = request.app.state
    cache = getattr(state, "purchase_receipt_cache", None)
    if cache is None:
        with _CREATE:
            cache = getattr(state, "purchase_receipt_cache", None)
            if cache is None:
                cache = state.purchase_receipt_cache = ReceiptCache()
    return cache


# ---- summary, options, listing --------------------------------------------------------------------------------------------------
def state_selected(r: Receipt, view: str = "open", state: str | None = None) -> bool:
    """The receipt state selection shared by the list and the summary: an explicit state (or "open") wins, else the view decides."""
    if state == "open":
        return r.is_open
    if state is not None:
        return r.state == state
    return view == "all" or r.is_open


def summarize(receipts: Iterable[Receipt], view: str = "open", state: str | None = None) -> dict:
    """Counts for the SELECTED states (each receipt in its one highest band) plus, for the hint line, how many receipts of every
    group exist in total, whatever is selected."""
    counts = {LEVEL_DELAYED: 0, LEVEL_HIGH: 0, LEVEL_CRITICAL: 0}
    groups = {g: 0 for g in GROUP_LABELS}
    open_count = 0
    for r in receipts:
        groups[r.group] += 1
        if not state_selected(r, view, state):
            continue
        counts[alert_level(r.delay_count) or LEVEL_DELAYED] += 1          # each receipt in its ONE highest band
        open_count += r.is_open
    total = sum(counts.values())
    return {"total": total, "delayed": counts[LEVEL_DELAYED], "highly_delayed": counts[LEVEL_HIGH],
            "critically_delayed": counts[LEVEL_CRITICAL], "open": open_count, "closed": total - open_count,
            "more_than_10": counts[LEVEL_HIGH] + counts[LEVEL_CRITICAL], "more_than_15": counts[LEVEL_CRITICAL],
            "view": view, "state": state, "all_groups": groups}


@dataclass(frozen=True)
class Filters:
    min_delay: int = THRESHOLD_DELAYED          # keep receipts whose Delay Count is GREATER than this (5, 10 or 15)
    level: str | None = None
    state: str | None = None                    # a raw state, or "open" (Ready, Waiting, Waiting Another Operation)
    view: str = "open"                          # "open" (default) or "all" (adds Done, Cancelled and Draft); an explicit state wins
    supplier_id: int | None = None
    scheduled_from: date | None = None          # business-day (Asia/Kolkata) dates, inclusive
    scheduled_to: date | None = None
    purchase_id: int | None = None
    purchase_text: str | None = None            # part of the purchase order number
    search: str | None = None                   # receipt number or source document


SORT_FIELDS = ("delay_count", "scheduled_date", "number", "supplier", "state", "purchase_order", "responsible")


def _ist_date(value: datetime | None) -> date | None:
    from app.purchases.intelligence import business_date          # late import: that module imports the purchase service
    return business_date(value)


def _matches(r: Receipt, f: Filters) -> bool:
    if r.delay_count <= f.min_delay:
        return False
    if f.level is not None and alert_level(r.delay_count) != f.level:
        return False
    if not state_selected(r, f.view, f.state):
        return False
    if f.supplier_id is not None and (r.supplier is None or r.supplier[0] != f.supplier_id):
        return False
    if f.scheduled_from is not None or f.scheduled_to is not None:
        d = _ist_date(r.scheduled)
        if d is None or (f.scheduled_from and d < f.scheduled_from) or (f.scheduled_to and d > f.scheduled_to):
            return False
    if f.purchase_id is not None and (r.purchase is None or r.purchase[0] != f.purchase_id):
        return False
    if f.purchase_text and f.purchase_text.casefold() not in (r.purchase[1] if r.purchase else "").casefold():
        return False
    if f.search:
        needle = f.search.casefold()
        if needle not in (r.number or "").casefold() and needle not in (r.origin or "").casefold():
            return False
    return True


def _sort_value(r: Receipt, field: str):
    """A comparable value, or None when the field is empty (empty values always sort last)."""
    if field == "delay_count":
        return r.delay_count
    if field == "scheduled_date":
        return r.scheduled
    if field == "number":
        return (r.number or "").casefold() or None
    if field == "supplier":
        return (r.supplier[1].casefold(), r.supplier[0]) if r.supplier else None
    if field == "state":
        return STATE_LABELS.get(r.state, r.state or "").casefold() or None
    if field == "purchase_order":
        return (r.purchase[1].casefold(), r.purchase[0]) if r.purchase else None
    if field == "responsible":
        return (r.responsible[1].casefold(), r.responsible[0]) if r.responsible else None
    raise ValueError("unknown sort field")


def list_receipts(receipts: Sequence[Receipt], f: Filters, *, page: int, page_size: int, sort: str = "delay_count",
                  direction: str = "desc") -> tuple[list[Receipt], int]:
    if sort not in SORT_FIELDS or direction not in ("asc", "desc"):
        raise ValueError("bad sort")
    matched = [r for r in receipts if _matches(r, f)]
    present = [r for r in matched if _sort_value(r, sort) is not None]
    absent = [r for r in matched if _sort_value(r, sort) is None]
    present.sort(key=lambda r: (_sort_value(r, sort), r.id), reverse=direction == "desc")
    absent.sort(key=lambda r: r.id)
    ordered = present + absent
    start = (page - 1) * page_size
    return ordered[start:start + page_size], len(ordered)


def options(receipts: Iterable[Receipt]) -> dict:
    suppliers: dict[int, str] = {}
    states: dict[str | None, int] = {}
    for r in receipts:
        if r.supplier:
            suppliers[r.supplier[0]] = r.supplier[1]
        states[r.state] = states.get(r.state, 0) + 1
    known = [{"state": s, "label": STATE_LABELS[s], "count": states[s]} for s in STATE_NAMES if s in states]
    other = sum(n for s, n in states.items() if s not in STATE_LABELS)
    if other:
        known.append({"state": None, "label": "Other / unknown", "count": other})
    return {"suppliers": [{"id": i, "name": n} for i, n in sorted(suppliers.items(), key=lambda kv: (kv[1].casefold(), kv[0]))][:MAX_OPTIONS],
            "states": known}


# ---- output shaping ---------------------------------------------------------------------------------------------------------------
def _iso(value: datetime | None) -> str | None:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ") if value else None


def _pair(p) -> dict | None:
    return {"id": p[0], "name": p[1]} if p else None


def receipt_out(r: Receipt, receipt_url: str | None) -> dict:
    level = alert_level(r.delay_count) or LEVEL_DELAYED
    return {"id": r.id, "number": r.number, "delay_count": r.delay_count, "alert_level": level, "alert_label": LEVEL_LABELS[level],
            "state": r.state, "state_label": STATE_LABELS.get(r.state, "Other" if r.state else "No status"), "is_open": r.is_open,
            "state_group": r.group,
            "scheduled_date": _iso(r.scheduled), "date_done": _iso(r.done), "created": _iso(r.created), "origin": r.origin,
            "picking_type": _pair(r.picking_type), "supplier": _pair(r.supplier), "destination": _pair(r.destination),
            "responsible": _pair(r.responsible), "purchase_order": _pair(r.purchase), "record_url": receipt_url}


def move_out(m: Move, receipt_state: str | None = None) -> dict:
    """Quantities by the receipt's state: Done shows the real Quantity; any other state shows no received quantity and the full demand."""
    def q(v):
        return None if v is None else format(v.normalize(), "f")
    status = m.received_status(receipt_state)
    return {"id": m.id, "product": _pair(m.product), "unit": _pair(m.uom), "ordered": q(m.ordered),
            "received": q(m.received) if status == RECEIVED else None, "received_status": status,
            "remaining": q(m.remaining(receipt_state)), "remaining_is_calculated": True}
