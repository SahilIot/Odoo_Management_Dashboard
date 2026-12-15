"""Read-only Purchase queries over the synchronised cache.

Records are read only through the department-scoped cache reader (app/sync/purchase_cache.py) and reduced to the ten
approved fields. Filtering, search and totals are computed in Python, so behaviour is identical on PostgreSQL
and SQLite. Nothing here writes, contacts Odoo or reads any field other than the approved ones.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Iterable, Sequence

from sqlalchemy.orm import Session

from app.auth.scope import DepartmentScope
from app.purchases import rules
from app.purchases.links import MODEL, build_purchase_url
from app.sync.approved_fields import APPROVED_FIELDS
from app.sync.purchase_cache import MAX_ORDERS, purchase_as_of, purchase_rows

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
    if f.date_from or f.date_to:
        when = rules.to_date(o.date_order if f.date_field == "order" else o.date_planned)
        if when is None or (f.date_from and when < f.date_from) or (f.date_to and when > f.date_to):
            return False
    return True


def _sort_key(o: Order):
    return (o.date_order.timestamp() if o.date_order else float("-inf"), o.id)


def list_orders(orders: Sequence[Order], f: Filters, *, page: int, page_size: int) -> tuple[list[Order], int]:
    """Filtered, newest order date first (missing dates last), then highest id. Returns (page items, total matches)."""
    matched = sorted((o for o in orders if _matches(o, f)), key=_sort_key, reverse=True)
    start = (page - 1) * page_size
    return matched[start:start + page_size], len(matched)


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
