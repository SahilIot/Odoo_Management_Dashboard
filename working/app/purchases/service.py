"""Read-only Purchase queries over the synchronised cache.

Records are read only through the department-scoped cache reader (app/sync/purchase_cache.py) and reduced to the ten
approved fields. Filtering, search and totals are computed in Python, so behaviour is identical on PostgreSQL
and SQLite. Nothing here writes, contacts Odoo or reads any field other than the approved ones.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Iterable, Sequence

from sqlalchemy.orm import Session

from app.auth.scope import DepartmentScope
from app.purchases import rules
from app.purchases.links import MODEL, build_purchase_url
from app.sync.approved_fields import APPROVED_FIELDS
from app.sync import purchase_cache
from app.sync.purchase_cache import (STALE_AFTER, purchase_as_of, purchase_row_by_id, purchase_rows, purchase_rows_flagged,
                                     purchase_sync_runs)

MAX_OPTIONS = 500
DATE_FIELDS = ("order", "expected")


@dataclass(frozen=True)
class Order:
    id: int
    number: str | None
    supplier: tuple[int, str] | None
    date_order: datetime | None
    date_planned: datetime | None
    responsible: tuple[int, str] | None
    state: str | None
    amount: Decimal | None
    currency: tuple[int, str] | None
    write_date: datetime | None

    @property
    def group(self) -> str:
        return rules.group_of(self.state)

    @property
    def is_open(self) -> bool:
        return rules.is_open(self.state)


@dataclass(frozen=True)
class Filters:
    search: str | None = None
    status: str | None = None          # a raw state
    group: str | None = None           # draft|pending_approval|confirmed|cancelled|open|closed
    supplier_id: int | None = None
    user_id: int | None = None
    unassigned: bool = False
    date_field: str = "order"
    date_from: date | None = None
    date_to: date | None = None
    # Stage 7C: derived from the approved order date / expected date only. ``today`` is the business date (Asia/Kolkata).
    age: str | None = None             # within_3 | over_3 | over_7 | over_15  (whole days since the ORDER date)
    schedule: str | None = None        # on_time | approaching | passed | none  (confirmed open orders only)
    today: date | None = None


AGE_FILTERS = ("within_3", "over_3", "over_7", "over_15")
SCHEDULE_FILTERS = ("on_time", "approaching", "passed", "none")
APPROACHING_DAYS = 3


def _ist_date(value: datetime | None) -> date | None:
    from app.purchases.intelligence import business_date   # the one definition of the business day (imported late: it imports this module)
    return business_date(value)


def _age_matches(o: Order, age: str, today: date) -> bool:
    placed = _ist_date(o.date_order)
    if placed is None:
        return False                                      # no order date: the age is unknown, so no age filter matches
    days = (today - placed).days
    if days < 0:
        return False                                      # an order date in the future has no age yet
    return {"within_3": days <= 3, "over_3": days > 3, "over_7": days > 7, "over_15": days > 15}[age]


def _schedule_matches(o: Order, schedule: str, today: date) -> bool:
    if o.state != "purchase":                             # only confirmed open orders have a delivery schedule to monitor
        return False
    planned = _ist_date(o.date_planned)
    if schedule == "none":
        return planned is None
    if planned is None:
        return False
    ahead = (planned - today).days
    return {"on_time": ahead >= 0, "approaching": 0 <= ahead <= APPROACHING_DAYS, "passed": ahead < 0}[schedule]


def _text(value) -> str | None:
    return value[:rules.MAX_NAME_LENGTH] if isinstance(value, str) and value else None


def to_order(row) -> Order | None:
    """A cached row -> Order (approved fields only). A row whose external id is not a positive integer is skipped."""
    if not rules.valid_record_id(row.odoo_id):
        return None
    d = row.data if isinstance(row.data, dict) else {}
    approved = set(APPROVED_FIELDS[MODEL])
    d = {k: v for k, v in d.items() if k in approved}
    state = d.get("state")
    return Order(id=row.odoo_id, number=_text(d.get("name")), supplier=rules.relation_pair(d.get("partner_id")),
                 date_order=rules.parse_odoo_datetime(d.get("date_order")),
                 date_planned=rules.parse_odoo_datetime(d.get("date_planned")),
                 responsible=rules.relation_pair(d.get("user_id")),
                 state=state if isinstance(state, str) and state else None, amount=rules.parse_amount(d.get("amount_total")),
                 currency=rules.relation_pair(d.get("currency_id")),
                 write_date=rules.parse_odoo_datetime(d.get("write_date") or row.odoo_write_date))


def load_orders(session: Session, scope: DepartmentScope) -> list[Order]:
    return [o for o in map(to_order, purchase_rows(session, scope)) if o is not None]


def load_orders_flagged(session: Session, scope: DepartmentScope) -> tuple[list[Order], bool]:
    """``load_orders`` plus a flag: True when the cache holds more orders than the display limit (the rest are not shown)."""
    rows, truncated = purchase_rows_flagged(session, scope)
    return [o for o in map(to_order, rows) if o is not None], truncated


def load_order(session: Session, scope: DepartmentScope, order_id: int) -> Order | None:
    """One order by id through a scoped primary-key lookup; it does not load the rest of the cache."""
    row = purchase_row_by_id(session, scope, order_id)
    return to_order(row) if row is not None else None


def record_limit() -> int:
    """The display limit reported to clients alongside ``truncated``."""
    return purchase_cache.MAX_ORDERS


def data_as_of(session: Session, scope: DepartmentScope) -> datetime | None:
    return purchase_as_of(session, scope)


# ---- KPIs and distributions ------------------------------------------------------------------------------------------------
def summarize(orders: Iterable[Order]) -> dict:
    orders = list(orders)
    groups = {g: 0 for g in rules.GROUPS}
    other = open_count = unassigned = 0
    money: dict[tuple[int | None, str], list] = {}
    for o in orders:
        g = o.group
        if g == rules.GROUP_OTHER:
            other += 1
        else:
            groups[g] += 1
        open_count += o.is_open
        unassigned += o.responsible is None
        if g == rules.GROUP_CONFIRMED and o.amount is not None:
            cid, cname = o.currency if o.currency else (None, "Unknown currency")
            entry = money.setdefault((cid, cname), [0, Decimal("0.00")])
            entry[0] += 1
            entry[1] += o.amount
    confirmed_value = [{"currency_id": cid, "currency": cname, "confirmed_orders": n, "confirmed_total": f"{total:.2f}"}
                       for (cid, cname), (n, total) in sorted(money.items(), key=lambda kv: (kv[0][1], kv[0][0] or 0))]
    return {"total": len(orders), "draft": groups[rules.GROUP_DRAFT], "pending_approval": groups[rules.GROUP_PENDING],
            "confirmed": groups[rules.GROUP_CONFIRMED], "cancelled": groups[rules.GROUP_CANCELLED], "other": other,
            "open": open_count, "closed": len(orders) - open_count, "unassigned": unassigned,
            "confirmed_value_by_currency": confirmed_value}


def status_distribution(orders: Iterable[Order]) -> list[dict]:
    counts: dict[str | None, int] = {}
    for o in orders:
        counts[o.state] = counts.get(o.state, 0) + 1
    known = [s for s in rules.KNOWN_STATES if s in counts]
    unknown = sorted((s for s in counts if s not in rules.STATE_GROUP), key=lambda s: (s is None, s or ""))
    return [{"state": s, "label": rules.STATE_LABELS.get(s, "Other" if s else "No status"),
             "group": rules.group_of(s), "is_open": rules.is_open(s), "count": counts[s]} for s in known + unknown]


# ---- listing ---------------------------------------------------------------------------------------------------------------
def _matches(o: Order, f: Filters) -> bool:
    if f.search and f.search.casefold() not in (o.number or "").casefold():
        return False
    if f.status is not None and o.state != f.status:
        return False
    if f.group is not None:
        if f.group == "open":
            if not o.is_open:
                return False
        elif f.group == "closed":
            if o.is_open:
                return False
        elif o.group != f.group:
            return False
    if f.supplier_id is not None and (o.supplier is None or o.supplier[0] != f.supplier_id):
        return False
    if f.unassigned and o.responsible is not None:
        return False
    if f.user_id is not None and (o.responsible is None or o.responsible[0] != f.user_id):
        return False
    if f.age is not None and (f.today is None or f.age not in AGE_FILTERS or not _age_matches(o, f.age, f.today)):
        return False
    if f.schedule is not None and (f.today is None or f.schedule not in SCHEDULE_FILTERS
                                   or not _schedule_matches(o, f.schedule, f.today)):
        return False
    if f.date_from or f.date_to:
        when = rules.to_date(o.date_order if f.date_field == "order" else o.date_planned)
        if when is None or (f.date_from and when < f.date_from) or (f.date_to and when > f.date_to):
            return False
    return True


def _sort_key(o: Order):
    return (o.date_order.timestamp() if o.date_order else float("-inf"), o.id)


SORT_FIELDS = ("order_date", "expected_date", "number", "supplier", "buyer", "status", "last_updated")
SORT_DIRECTIONS = ("asc", "desc")


def _sort_value(o: Order, field: str):
    """The value an order is sorted by, or None when it has none (such orders always come last, in either direction)."""
    if field == "order_date":
        return o.date_order.timestamp() if o.date_order else None
    if field == "expected_date":
        return o.date_planned.timestamp() if o.date_planned else None
    if field == "last_updated":
        return o.write_date.timestamp() if o.write_date else None
    if field == "number":
        return o.number.casefold() if o.number else None
    if field == "supplier":
        return o.supplier[1].casefold() if o.supplier else None
    if field == "buyer":
        return o.responsible[1].casefold() if o.responsible else None
    return rules.STATE_LABELS.get(o.state, "Other").casefold() if o.state else None


def list_orders(orders: Sequence[Order], f: Filters, *, page: int, page_size: int, sort: str = "order_date",
                direction: str = "desc") -> tuple[list[Order], int]:
    """Filtered and sorted (default: newest order date first, missing dates last, then highest id). Returns (page items, total matches).

    ``sort`` and ``direction`` are whitelisted by the caller; an unknown value falls back to the default. Orders without a value for the
    sort field are always last, whatever the direction; ties are broken by id in the same direction.
    """
    field = sort if sort in SORT_FIELDS else "order_date"
    descending = direction != "asc"
    matched = [o for o in orders if _matches(o, f)]
    present = sorted((o for o in matched if _sort_value(o, field) is not None), key=lambda o: (_sort_value(o, field), o.id),
                     reverse=descending)
    missing = sorted((o for o in matched if _sort_value(o, field) is None), key=lambda o: o.id, reverse=descending)
    ordered = present + missing
    start = (page - 1) * page_size
    return ordered[start:start + page_size], len(ordered)


def options(orders: Iterable[Order]) -> dict:
    suppliers: dict[int, str] = {}
    users: dict[int, str] = {}
    for o in orders:
        if o.supplier:
            suppliers.setdefault(o.supplier[0], o.supplier[1])
        if o.responsible:
            users.setdefault(o.responsible[0], o.responsible[1])

    def pack(d):
        items = sorted(d.items(), key=lambda kv: (kv[1].casefold(), kv[0]))[:MAX_OPTIONS]
        return [{"id": i, "name": n} for i, n in items]

    return {"suppliers": pack(suppliers), "users": pack(users)}


def order_out(o: Order, web_base: str | None) -> dict:
    def pair(p):
        return {"id": p[0], "name": p[1]} if p else None

    def iso(d):
        return d.strftime("%Y-%m-%dT%H:%M:%SZ") if d else None

    return {"id": o.id, "number": o.number, "supplier": pair(o.supplier), "order_date": iso(o.date_order),
            "expected_arrival": iso(o.date_planned), "responsible": pair(o.responsible), "unassigned": o.responsible is None,
            "state": o.state, "state_label": rules.STATE_LABELS.get(o.state, "Other" if o.state else "No status"),
            "group": o.group, "is_open": o.is_open,
            "amount_total": f"{o.amount:.2f}" if o.amount is not None else None,
            "currency": pair(o.currency), "last_updated": iso(o.write_date),
            "record_url": build_purchase_url(web_base, o.id)}


# ---- last sync status ------------------------------------------------------------------------------------------------------
# Error codes the synchroniser records. Anything else is reported as "other"; the stored error message is never returned.
SYNC_ERROR_CODES = frozenset({
    "stale_run", "database_error", "internal_error", "no_approved_fields", "bad_response", "bad_configuration", "bad_request",
    "bad_limit", "api_error", "auth_failed", "access_denied", "connection_failed", "timeout", "tls_failed", "host_unresolved",
    "http_status", "insecure_transport", "destination_not_allowed", "redirect_refused", "response_too_large",
    "unsupported_encoding", "method_not_allowed", "model_not_allowed", "model_unavailable", "field_not_approved",
    "forbidden_field", "unknown_field", "no_fields"})
SYNC_MODES = frozenset({"full", "incremental"})


def _utc(value: datetime) -> datetime:
    """Timezone-aware UTC. A naive value is taken to be UTC (the cache and the app clock both work in UTC)."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


SYNC_STATUSES = ("running", "success", "partial", "failed")


def _known_status(status) -> str:
    """Only the four statuses the synchroniser writes are ever returned; anything else is reported as failed."""
    return status if status in SYNC_STATUSES else "failed"


def _sync_state(run, now: datetime) -> str:
    if run is None:
        return "never_synced"
    status = _known_status(run.status)
    if status == "running":
        return "interrupted" if _utc(run.started_at) < _utc(now) - STALE_AFTER else "running"
    return status


def _sync_error(code: str | None) -> str | None:
    if code is None:
        return None
    return code if code in SYNC_ERROR_CODES else "other"


def _when(value: datetime | None) -> str | None:
    return _utc(value).strftime("%Y-%m-%dT%H:%M:%SZ") if value else None


def sync_status(session: Session, scope: DepartmentScope, now: datetime) -> dict:
    """Latest attempt, latest success and the derived state of the Purchase Order sync (read-only, sanitised)."""
    latest, success = purchase_sync_runs(session, scope)
    return sync_status_from_runs(latest, success, now)


def sync_status_from_runs(latest, success, now: datetime) -> dict:
    """The same sanitised status built from runs that were already read (no query)."""
    attempt = None if latest is None else {
        "status": _known_status(latest.status), "mode": latest.mode if latest.mode in SYNC_MODES else None,
        "started_at": _when(latest.started_at), "finished_at": _when(latest.finished_at),
        "records_seen": max(int(latest.records_seen or 0), 0), "error_code": _sync_error(latest.error_code)}
    last_ok = None if success is None else {
        "mode": success.mode if success.mode in SYNC_MODES else None, "started_at": _when(success.started_at),
        "finished_at": _when(success.finished_at), "records_seen": max(int(success.records_seen or 0), 0)}
    return {"state": _sync_state(latest, now), "latest_attempt": attempt, "last_success": last_ok,
            "stale_after_seconds": int(STALE_AFTER.total_seconds())}
