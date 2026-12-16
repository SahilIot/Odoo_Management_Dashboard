"""Approval and RFQ ageing for the Purchase Analytics "Purchase attention" section (Stage 7B.1c). Pure functions, no I/O.

Ages are ESTIMATES: whole business days (Asia/Kolkata) between ``date_order`` and today. ``date_order`` is neither the approval date
nor the date an RFQ was sent (those are not approved fields), and the labels say so. Orders without an order date are counted as
not assessable, and orders dated in the future are counted separately; neither is placed in an ageing bucket. Open orders only.
The over-threshold rule is the same one the follow-up list uses (strictly more than the threshold), so the two always agree.
"""
from __future__ import annotations

from datetime import date
from typing import Sequence

from app.purchases import intelligence as ix
from app.purchases.service import Order

APPROVAL_STATES = frozenset({"to approve"})
RFQ_STATES = frozenset({"draft", "sent"})
# (label, first day, last day or None). Boundaries sit on the 7 and 14 day thresholds, so a bucket is wholly over or wholly within one.
BUCKETS: tuple[tuple[str, int, int | None], ...] = (
    ("0-7 days", 0, 7), ("8-14 days", 8, 14), ("15-30 days", 15, 30), ("31-90 days", 31, 90), ("91-365 days", 91, 365),
    ("Over 365 days", 366, None))


def _bucket_index(age: int) -> int:
    for i, (_label, low, high) in enumerate(BUCKETS):
        if age >= low and (high is None or age <= high):
            return i
    return len(BUCKETS) - 1


def age_group(orders: Sequence[Order], states: frozenset, threshold_days: int, today: date) -> dict:
    counts = [0] * len(BUCKETS)
    total = over = missing = future = 0
    oldest: int | None = None
    for o in orders:
        if o.state not in states:
            continue
        total += 1
        age = ix.order_age_days(o, today)
        if age is None:
            missing += 1
            continue
        if age < 0:
            future += 1
            continue
        counts[_bucket_index(age)] += 1
        over += age > threshold_days
        oldest = age if oldest is None else max(oldest, age)
    return {"total": total, "over_threshold": over, "threshold_days": threshold_days, "not_assessable": missing,
            "future_dated": future, "oldest_days": oldest,
            "ageing": [{"bucket": label, "min_days": low, "max_days": high, "count": counts[i], "over_threshold": low > threshold_days}
                       for i, (label, low, high) in enumerate(BUCKETS)]}


def attention(orders: Sequence[Order], today: date) -> dict:
    return {"approval": age_group(orders, APPROVAL_STATES, ix.APPROVAL_AGE_DAYS, today),
            "rfq": age_group(orders, RFQ_STATES, ix.RFQ_AGE_DAYS, today), "age_note": ix.AGE_ESTIMATE_NOTE}
