"""Approved Purchase business rules (docs/purchase_business_rules_decisions.md). Pure functions, no I/O.

* Draft = draft, sent. Pending approval = to approve. Confirmed = purchase, done. Cancelled = cancel.
* Closed = done or cancel. Every other state (including an unrecognised one) is open.
* Receipt and invoice status never decide whether an order is closed (those fields are not even read).
* Money is never converted: totals are kept per currency.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

GROUP_DRAFT, GROUP_PENDING, GROUP_CONFIRMED, GROUP_CANCELLED = "draft", "pending_approval", "confirmed", "cancelled"
GROUP_OTHER = "other"
STATE_GROUP: dict[str, str] = {"draft": GROUP_DRAFT, "sent": GROUP_DRAFT, "to approve": GROUP_PENDING,
                               "purchase": GROUP_CONFIRMED, "done": GROUP_CONFIRMED, "cancel": GROUP_CANCELLED}
CLOSED_STATES = frozenset({"done", "cancel"})
GROUPS = (GROUP_DRAFT, GROUP_PENDING, GROUP_CONFIRMED, GROUP_CANCELLED)
STATE_LABELS = {"draft": "RFQ", "sent": "RFQ Sent", "to approve": "To Approve", "purchase": "Purchase Order",
                "done": "Locked", "cancel": "Cancelled"}
MAX_NAME_LENGTH = 128


def group_of(state: str | None) -> str:
    return STATE_GROUP.get(state, GROUP_OTHER) if isinstance(state, str) else GROUP_OTHER


def is_closed(state: str | None) -> bool:
    return isinstance(state, str) and state in CLOSED_STATES


def is_open(state: str | None) -> bool:
    return not is_closed(state)


def relation_pair(value: Any) -> tuple[int, str] | None:
    """A many2one as stored (``[id, display name]``) -> ``(id, name)``; anything else -> None (treated as empty)."""
    if isinstance(value, (list, tuple)) and len(value) == 2:
        rec_id, name = value
        if isinstance(rec_id, int) and not isinstance(rec_id, bool) and rec_id > 0 and isinstance(name, str):
            return rec_id, name[:MAX_NAME_LENGTH]
    return None


def as_utc(now: datetime) -> datetime:
    """A naive time is taken to be UTC; an aware one is converted."""
    return now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)


def parse_odoo_datetime(value: Any) -> datetime | None:
    """Odoo sends UTC as ``YYYY-MM-DD HH:MM:SS`` (or a bare date). Anything else -> None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def parse_amount(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    if not amount.is_finite():
        return None
    return amount.quantize(Decimal("0.01"))


def valid_record_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 2_147_483_647
