"""Purchase Intelligence calculations. Pure functions over cached orders: no I/O, no Odoo, no database.

Only the ten approved ``purchase.order`` fields are used. Every value is labelled with where it comes from:

* ``Odoo source``  a cached Odoo field, shown as stored;
* ``Calculated``   derived exactly from cached fields (a day count, a total, a count);
* ``Estimated``    derived from a field that only approximates what is meant (the order date standing in for the
                   approval or RFQ request date); never an Odoo fact;
* ``Unavailable``  not in the approved cache at all (receipts, invoices, supplier contacts, approval date, history).

Business time: dates are compared in Asia/Kolkata (UTC+05:30, no daylight saving, so a fixed offset is exact).
"Today" is the current date in that zone. ``date_planned`` is a UTC date-time that is converted to that zone first.

Interpretations (docs/purchase_business_rules_decisions.md still decides open and closed):
* "Confirmed and open" means state ``purchase`` only: ``done`` (locked) and ``cancel`` are excluded.
* "Open" means every state except ``done`` and ``cancel`` (RFQ, RFQ Sent, To Approve, Purchase Order, unknown).
* Money is never converted; totals are kept per currency.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Iterable, Sequence

from app.purchases import rules
from app.purchases.service import Order, status_distribution

BUSINESS_TZ_NAME = "Asia/Kolkata"
BUSINESS_TZ = timezone(timedelta(hours=5, minutes=30), BUSINESS_TZ_NAME)

SRC_ODOO, SRC_CALC, SRC_EST, SRC_NA = "Odoo source", "Calculated", "Estimated", "Unavailable"
DATA_SOURCE_TEXT = "Cached Odoo TEST data from the last synchronisation (not a live Odoo query)."
LABEL_EXPECTED_PASSED = "Expected date passed — receipt status unknown"
RECEIPT_NOTE = ("Receipt status is not available in the approved data, so this does not mean the goods have not "
                "been received.")
APPROVAL_AGE_DAYS = 7
RFQ_AGE_DAYS = 14
AGE_ESTIMATE_NOTE = ("Estimated from the order date (date_order), not from the approval or RFQ request date, which "
                     "is not available.")
UNKNOWN_CURRENCY = "Unknown currency"

RULE_EXPECTED_PASSED = "expected_date_passed"
RULE_APPROVAL = "approval_over_7_days"
RULE_RFQ = "rfq_over_14_days"
RULE_NO_BUYER = "missing_buyer"
RULE_NO_DATE = "missing_expected_date"
RULES = (RULE_EXPECTED_PASSED, RULE_APPROVAL, RULE_RFQ, RULE_NO_BUYER, RULE_NO_DATE)

# (label, first day, last day or None for open-ended)
AGEING_BUCKETS: tuple[tuple[str, int, int | None], ...] = (
    ("1-7 days", 1, 7), ("8-30 days", 8, 30), ("31-90 days", 31, 90), ("91-365 days", 91, 365), ("Over 365 days", 366, None))

UNAVAILABLE_INFORMATION = (
    {"item": "Receipt status and goods received", "reason": "Not an approved field; receipts are not read."},
    {"item": "Received quantities and order lines", "reason": "Order lines are not an approved field."},
    {"item": "Invoice status", "reason": "Not an approved field; invoices are not read."},
    {"item": "Supplier phone or e-mail", "reason": "Supplier contact details are not approved; only the supplier name is cached."},
    {"item": "Approval date", "reason": "Not an approved field; the order date is used as an estimate where stated."},
    {"item": "History of delivery-date changes", "reason": "Only the current expected date is cached; change history needs separate approval."},
)

ORDER_FIELD_SOURCES = {
    "number": SRC_ODOO, "supplier": SRC_ODOO, "buyer": SRC_ODOO, "state": SRC_ODOO, "order_date": SRC_ODOO,
    "expected_arrival": SRC_ODOO, "amount_total": SRC_ODOO, "currency": SRC_ODOO, "last_updated": SRC_ODOO,
    "expected_date": SRC_CALC, "days_elapsed": SRC_CALC, "age_days_estimate": SRC_EST, "receipt_status": SRC_NA,
}


# ---- business time ---------------------------------------------------------------------------------------------------------
def business_today(now: datetime) -> date:
    aware = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now
    return aware.astimezone(BUSINESS_TZ).date()


def business_date(value: datetime | None) -> date | None:
    """A cached UTC date-time as a calendar date in Asia/Kolkata."""
    return value.astimezone(BUSINESS_TZ).date() if value else None


def iso_date(value: date | None) -> str | None:
    return value.isoformat() if value else None


# ---- per-order facts -------------------------------------------------------------------------------------------------------
def is_confirmed_open(o: Order) -> bool:
    return o.state == "purchase"


def days_past_expected(o: Order, today: date) -> int | None:
    """Whole days since the expected date, or None unless a confirmed open order's expected date is before today."""
    if not is_confirmed_open(o):
        return None
    planned = business_date(o.date_planned)
    if planned is None:
        return None
    days = (today - planned).days
    return days if days >= 1 else None


def order_age_days(o: Order, today: date) -> int | None:
    """Estimated age: whole days since the order date (never the write date). None when the date is missing."""
    placed = business_date(o.date_order)
    return None if placed is None else (today - placed).days


def bucket_of(days: int) -> str:
    for label, low, high in AGEING_BUCKETS:
        if days >= low and (high is None or days <= high):
            return label
    return AGEING_BUCKETS[0][0]


def _ageing(days: Iterable[int]) -> list[dict]:
    counts = {label: 0 for label, _, _ in AGEING_BUCKETS}
    for d in days:
        counts[bucket_of(d)] += 1
    return [{"bucket": label, "min_days": low, "max_days": high, "count": counts[label]} for label, low, high in AGEING_BUCKETS]


def _pair(p):
    return {"id": p[0], "name": p[1]} if p else None


def _money(orders: Iterable[Order], pick) -> list[dict]:
    """Per-currency totals for the orders ``pick`` accepts. Orders without an amount are counted, never added."""
    table: dict[tuple[int | None, str], list] = {}
    for o in orders:
        if not pick(o):
            continue
        cid, cname = o.currency if o.currency else (None, UNKNOWN_CURRENCY)
        row = table.setdefault((cid, cname), [0, Decimal("0.00"), 0])
        if o.amount is None:
            row[2] += 1
        else:
            row[0] += 1
            row[1] += o.amount
    return [{"currency_id": cid, "currency": cname, "orders": n, "total": f"{total:.2f}", "orders_without_amount": missing}
            for (cid, cname), (n, total, missing) in sorted(table.items(), key=lambda kv: (kv[0][1], kv[0][0] or 0))]


# ---- overview --------------------------------------------------------------------------------------------------------------
def overview(orders: Sequence[Order], today: date) -> dict:
    passed = {o.id: d for o in orders if (d := days_past_expected(o, today)) is not None}
    open_orders = [o for o in orders if o.is_open]
    confirmed_open = [o for o in orders if is_confirmed_open(o)]
    currencies: dict[tuple[int | None, str], dict] = {}

    def slot(o: Order) -> dict:
        cid, cname = o.currency if o.currency else (None, UNKNOWN_CURRENCY)
        return currencies.setdefault((cid, cname), {"currency_id": cid, "currency": cname})

    def merge(name: str, rows: list[dict]) -> None:
        for r in rows:
            entry = currencies.setdefault((r["currency_id"], r["currency"]), {"currency_id": r["currency_id"], "currency": r["currency"]})
            entry[f"{name}_orders"], entry[f"{name}_total"], entry[f"{name}_orders_without_amount"] = r["orders"], r["total"], r["orders_without_amount"]

    merge("confirmed", _money(orders, lambda o: o.group == rules.GROUP_CONFIRMED))
    merge("open_confirmed", _money(orders, is_confirmed_open))
    merge("expected_date_passed", _money(orders, lambda o: o.id in passed))
    totals = []
    for key in sorted(currencies, key=lambda k: (k[1], k[0] or 0)):
        e = currencies[key]
        for name in ("confirmed", "open_confirmed", "expected_date_passed"):
            e.setdefault(f"{name}_orders", 0)
            e.setdefault(f"{name}_total", "0.00")
            e.setdefault(f"{name}_orders_without_amount", 0)
        totals.append(e)
    return {
        "total": len(orders),
        "by_state": status_distribution(orders),
        "open": len(open_orders),
        "open_confirmed": len(confirmed_open),
        "unassigned_buyer": {"all": sum(o.responsible is None for o in orders), "open": sum(o.responsible is None for o in open_orders)},
        "missing_expected_date": {"all": sum(o.date_planned is None for o in orders),
                                  "open": sum(o.date_planned is None for o in open_orders),
                                  "confirmed_open": sum(o.date_planned is None for o in confirmed_open)},
        "expected_date_passed": {"label": LABEL_EXPECTED_PASSED, "count": len(passed), "max_days": max(passed.values(), default=0),
                                 "note": RECEIPT_NOTE, "receipt_status": SRC_NA},
        "ageing": _ageing(passed.values()),
        "currency_totals": totals,
    }


OVERVIEW_PROVENANCE = {
    "total": SRC_CALC, "by_state": SRC_CALC, "open": SRC_CALC, "open_confirmed": SRC_CALC, "unassigned_buyer": SRC_CALC,
    "missing_expected_date": SRC_CALC, "expected_date_passed": SRC_CALC, "ageing": SRC_CALC, "currency_totals": SRC_CALC,
    "receipt_status": SRC_NA,
}


# ---- late (expected date passed) ------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class OrderFilter:
    supplier_id: int | None = None
    user_id: int | None = None
    unassigned: bool = False

    def accepts(self, o: Order) -> bool:
        if self.supplier_id is not None and (o.supplier is None or o.supplier[0] != self.supplier_id):
            return False
        if self.unassigned and o.responsible is not None:
            return False
        if self.user_id is not None and (o.responsible is None or o.responsible[0] != self.user_id):
            return False
        return True


def _order_facts(o: Order, web_base_builder) -> dict:
    return {"id": o.id, "number": o.number, "supplier": _pair(o.supplier), "buyer": _pair(o.responsible),
            "state": o.state, "state_label": rules.STATE_LABELS.get(o.state, "Other" if o.state else "No status"),
            "order_date": o.date_order.strftime("%Y-%m-%dT%H:%M:%SZ") if o.date_order else None,
            "expected_arrival": o.date_planned.strftime("%Y-%m-%dT%H:%M:%SZ") if o.date_planned else None,
            "expected_date": iso_date(business_date(o.date_planned)),
            "amount_total": f"{o.amount:.2f}" if o.amount is not None else None, "currency": _pair(o.currency),
            "last_updated": o.write_date.strftime("%Y-%m-%dT%H:%M:%SZ") if o.write_date else None,
            "record_url": web_base_builder(o.id)}


def late(orders: Sequence[Order], today: date, flt: OrderFilter, *, min_days: int, page: int, page_size: int, url_for) -> dict:
    rows = [(o, d) for o in orders if (d := days_past_expected(o, today)) is not None and d >= min_days and flt.accepts(o)]
    rows.sort(key=lambda r: (-r[1], r[0].id))
    start = (page - 1) * page_size
    items = [{**_order_facts(o, url_for), "days_elapsed": d, "label": LABEL_EXPECTED_PASSED, "receipt_status": SRC_NA}
             for o, d in rows[start:start + page_size]]
    return {"label": LABEL_EXPECTED_PASSED, "note": RECEIPT_NOTE, "total": len(rows), "items": items,
            "ageing": _ageing(d for _, d in rows), "currency_totals": _money((o for o, _ in rows), lambda o: True),
            "max_days": max((d for _, d in rows), default=0)}


# ---- suppliers -------------------------------------------------------------------------------------------------------------
def suppliers(orders: Sequence[Order], today: date, *, page: int, page_size: int) -> dict:
    groups: dict[int | None, dict] = {}
    for o in orders:
        if not o.is_open:
            continue
        sid = o.supplier[0] if o.supplier else None
        g = groups.setdefault(sid, {"supplier": _pair(o.supplier), "orders": [], "passed": 0})
        g["orders"].append(o)
        g["passed"] += days_past_expected(o, today) is not None
    rows = []
    for sid, g in groups.items():
        os_ = g["orders"]
        rows.append({"supplier": g["supplier"], "open_orders": len(os_),
                     "confirmed_open_orders": sum(is_confirmed_open(o) for o in os_),
                     "draft_orders": sum(o.group == rules.GROUP_DRAFT for o in os_),
                     "pending_approval_orders": sum(o.group == rules.GROUP_PENDING for o in os_),
                     "expected_date_passed_orders": g["passed"],
                     "currency_totals": _money(os_, lambda o: True)})
    rows.sort(key=lambda r: (-r["open_orders"], (r["supplier"]["name"].casefold() if r["supplier"] else "￿"),
                             r["supplier"]["id"] if r["supplier"] else 0))
    for rank, r in enumerate(rows, 1):
        r["rank"] = rank
    start = (page - 1) * page_size
    return {"total_suppliers": sum(r["supplier"] is not None for r in rows),
            "open_orders_without_supplier": next((r["open_orders"] for r in rows if r["supplier"] is None), 0),
            "total_groups": len(rows), "open_orders": sum(r["open_orders"] for r in rows),
            "items": rows[start:start + page_size]}


# ---- follow-up -------------------------------------------------------------------------------------------------------------
def _reasons(o: Order, today: date) -> tuple[list[dict], dict]:
    """The follow-up reasons of one order and which age rules could not be assessed (missing order date)."""
    reasons: list[dict] = []
    skipped = {RULE_APPROVAL: False, RULE_RFQ: False}
    days = days_past_expected(o, today)
    if days is not None:
        reasons.append({"rule": RULE_EXPECTED_PASSED, "basis": SRC_CALC, "days": days,
                        "text": f"{LABEL_EXPECTED_PASSED}: the expected date was {days} day(s) ago. {RECEIPT_NOTE}"})
    age = order_age_days(o, today)
    if o.state == "to approve":
        if age is None:
            skipped[RULE_APPROVAL] = True
        elif age > APPROVAL_AGE_DAYS:
            reasons.append({"rule": RULE_APPROVAL, "basis": SRC_EST, "days": age,
                            "text": f"Awaiting approval; the order date is about {age} day(s) ago (more than {APPROVAL_AGE_DAYS}). {AGE_ESTIMATE_NOTE}"})
    if o.state in ("draft", "sent"):
        if age is None:
            skipped[RULE_RFQ] = True
        elif age > RFQ_AGE_DAYS:
            reasons.append({"rule": RULE_RFQ, "basis": SRC_EST, "days": age,
                            "text": f"{rules.STATE_LABELS[o.state]} for about {age} day(s) (more than {RFQ_AGE_DAYS}). {AGE_ESTIMATE_NOTE}"})
    if o.is_open and o.responsible is None:
        reasons.append({"rule": RULE_NO_BUYER, "basis": SRC_CALC, "days": None,
                        "text": "No responsible buyer is assigned in Odoo, so nobody owns this open order."})
    if is_confirmed_open(o) and o.date_planned is None:
        reasons.append({"rule": RULE_NO_DATE, "basis": SRC_CALC, "days": None,
                        "text": "Confirmed order with no expected delivery date in Odoo."})
    return reasons, skipped


def follow_up(orders: Sequence[Order], today: date, flt: OrderFilter, *, rule: str | None, page: int, page_size: int, url_for) -> dict:
    counts = {r: 0 for r in RULES}
    not_assessable = {RULE_APPROVAL: 0, RULE_RFQ: 0}
    matched: list[tuple[Order, list[dict]]] = []
    for o in orders:
        if not flt.accepts(o):
            continue
        reasons, skipped = _reasons(o, today)
        for r in reasons:
            counts[r["rule"]] += 1
        for k, v in skipped.items():
            not_assessable[k] += v
        if reasons and (rule is None or any(r["rule"] == rule for r in reasons)):
            matched.append((o, reasons))
    matched.sort(key=lambda m: (-len(m[1]), -max((r["days"] or 0) for r in m[1]), m[0].id))
    start = (page - 1) * page_size
    items = []
    for o, reasons in matched[start:start + page_size]:
        items.append({**_order_facts(o, url_for), "reasons": reasons,
                      "who_to_contact": {"buyer": _pair(o.responsible),
                                         "buyer_note": None if o.responsible else "No responsible buyer assigned in Odoo.",
                                         "supplier": _pair(o.supplier),
                                         "supplier_contact": SRC_NA}})
    return {"total": len(matched), "items": items, "rule_counts": counts, "not_assessable": not_assessable,
            "thresholds": {"approval_days": APPROVAL_AGE_DAYS, "rfq_days": RFQ_AGE_DAYS}, "age_note": AGE_ESTIMATE_NOTE}


def follow_up_people(orders: Sequence[Order], today: date, *, page: int, page_size: int) -> dict:
    """Who has orders needing follow-up: one row per responsible buyer (and one for orders with no buyer).

    Only the reasons of ``_reasons`` are used (the same rules as the follow-up list), so nothing new is inferred. Buyers are
    the names stored in the cache; no contact details exist in the approved data, so none are returned.
    """
    groups: dict[int | None, dict] = {}
    for o in orders:
        reasons, _ = _reasons(o, today)
        if not reasons:
            continue
        bid = o.responsible[0] if o.responsible else None
        g = groups.setdefault(bid, {"buyer": _pair(o.responsible), "orders": 0, "rule_counts": {r: 0 for r in RULES},
                                    "oldest_days": None, "suppliers": set()})
        g["orders"] += 1
        for r in reasons:
            g["rule_counts"][r["rule"]] += 1
            if r["days"] is not None and (g["oldest_days"] is None or r["days"] > g["oldest_days"]):
                g["oldest_days"] = r["days"]
        g["suppliers"].add(o.supplier[0] if o.supplier else None)
    rows = []
    for g in groups.values():
        rows.append({"buyer": g["buyer"], "buyer_note": None if g["buyer"] else "No responsible buyer assigned in Odoo.",
                     "orders": g["orders"], "rule_counts": g["rule_counts"], "oldest_days": g["oldest_days"],
                     "suppliers": len(g["suppliers"] - {None}),
                     "contact_details": SRC_NA})
    rows.sort(key=lambda r: (r["buyer"] is None, -r["orders"], r["buyer"]["name"].casefold() if r["buyer"] else "",
                             r["buyer"]["id"] if r["buyer"] else 0))
    start = (page - 1) * page_size
    return {"total": len(rows), "orders_needing_follow_up": sum(r["orders"] for r in rows),
            "items": rows[start:start + page_size]}
