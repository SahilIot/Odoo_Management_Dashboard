"""Cached goods-receipt rows (stock.picking) as typed records, shared by the PO Receipt NEM - Delayed Orders list.

* The Delay Count is the number Odoo stores (``stock.picking.delayed_count``). It is never calculated, estimated or replaced from dates.
* Only incoming operations (``picking_type_code = 'incoming'``) are receipts. Anything else that reached the cache (an internal
  transfer, a delivery) is ignored, as is a row whose Delay Count is missing or not a whole number.
* Everything comes from the cache; nothing in this module contacts Odoo or writes anything.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.purchases import rules

STATE_LABELS = {"draft": "Draft", "waiting": "Waiting Another Operation", "confirmed": "Waiting", "assigned": "Ready",
                "done": "Done", "cancel": "Cancelled"}
MAX_NAME = 128
MAX_COUNT = 100_000_000        # a Delay Count above this is treated as invalid data, not displayed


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


def _text(value) -> str | None:
    return value[:MAX_NAME] if isinstance(value, str) and value else None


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


def _iso(value: datetime | None) -> str | None:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ") if value else None
