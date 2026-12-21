"""Per-model lists of fields the owner has approved for storage.

Field names are never assumed: the owner approves them explicitly. Only ``purchase.order`` has an approved
list (Stage A, exactly ten fields). Every other model's list is EMPTY on purpose: while a list is empty,
nothing is stored for that model and a sync run for it fails with a clear message instead of guessing.
An approved field is still checked against the live field catalogue before any sync (see
``validate_approved_fields``), and relational fields keep to their id and display name (see
``ID_AND_NAME_ONLY``).
"""
from __future__ import annotations

ALLOWED_MODELS: tuple[str, ...] = (
    "purchase.order", "project.task", "maintenance.request", "quality.alert", "helpdesk.ticket",
)

# Stage A: the ten purchase.order fields approved by the project owner. Nothing else may be requested or stored.
# Deliberately NOT approved: activity_state, activity_date_deadline, notes, order_line, message_ids,
# activity_ids, followers, attachments, addresses, e-mail or any employee data.
PURCHASE_ORDER_APPROVED_FIELDS: tuple[str, ...] = (
    "id", "name", "partner_id", "date_order", "date_planned", "user_id", "state", "amount_total", "currency_id",
    "write_date",
)

APPROVED_FIELDS: dict[str, tuple[str, ...]] = {model: () for model in ALLOWED_MODELS}
APPROVED_FIELDS["purchase.order"] = PURCHASE_ORDER_APPROVED_FIELDS

# ---- Delayed Goods Receipts (owner-approved after the receipt metadata discovery) -----------------------------------------
# Kept apart from the five department models above on purpose: ``ALLOWED_MODELS`` and ``APPROVED_FIELDS`` are unchanged, so
# nothing that iterates the department models gains a model. The synchroniser, the read-only provider and the HTTPS
# transport use the combined SYNC_* views below. Names were verified with fields_get on the test server (Odoo 17.0+e):
# the Delay Count is the stored integer ``stock.picking.delayed_count``.
RECEIPT_MODELS: tuple[str, ...] = ("stock.picking", "stock.move")
RECEIPT_APPROVED_FIELDS: dict[str, tuple[str, ...]] = {
    "stock.picking": ("id", "name", "state", "delayed_count", "scheduled_date", "date_done", "create_date", "origin",
                      "picking_type_id", "picking_type_code", "partner_id", "location_dest_id", "user_id", "purchase_id",
                      "write_date"),
    "stock.move": ("id", "picking_id", "product_id", "product_uom", "product_uom_qty", "quantity", "purchase_line_id"),
}
# Relational receipt fields: id and display name only (the relation each one must point at is checked against the live fields).
RECEIPT_ID_AND_NAME_ONLY: dict[str, dict[str, str]] = {
    "stock.picking": {"picking_type_id": "stock.picking.type", "partner_id": "res.partner", "location_dest_id": "stock.location",
                      "user_id": "res.users", "purchase_id": "purchase.order"},
    "stock.move": {"picking_id": "stock.picking", "product_id": "product.product", "product_uom": "uom.uom",
                   "purchase_line_id": "purchase.order.line"},
}
# The ONLY record filter a receipt read may carry besides the id / write-date paging cursor: incoming operations, plus the one
# operation type the Incoming QC NEM section tracks (its operation code is "internal", so the code filter alone would miss it).
# Moves are selected through their receipt. Every term is plain text, so the filter is easy to validate exactly. Anything else is
# refused by the provider. ``picking_type_id.name`` is the standard operation-type name field (not yet confirmed on the test server).
TRACKED_OPERATION_TYPE = "Incoming QC NEM"
RECEIPT_DOMAIN_FILTERS: dict[str, list] = {
    "stock.picking": ["|", ["picking_type_code", "=", "incoming"], ["picking_type_id.name", "=", TRACKED_OPERATION_TYPE]],
    "stock.move": ["|", ["picking_id.picking_type_code", "=", "incoming"],
                   ["picking_id.picking_type_id.name", "=", TRACKED_OPERATION_TYPE]],
}

SYNC_MODELS: tuple[str, ...] = ALLOWED_MODELS + RECEIPT_MODELS
SYNC_APPROVED_FIELDS: dict[str, tuple[str, ...]] = {**APPROVED_FIELDS, **RECEIPT_APPROVED_FIELDS}

# Relational fields that may only ever hold a record id and its display name: [id, "display name"] or empty.
# Maps model -> {field: the only relation it may point at}. Nothing else about the related record is kept.
ID_AND_NAME_ONLY: dict[str, dict[str, str]] = {
    "purchase.order": {"partner_id": "res.partner", "user_id": "res.users", "currency_id": "res.currency"},
}
SYNC_ID_AND_NAME_ONLY: dict[str, dict[str, str]] = {**ID_AND_NAME_ONLY, **RECEIPT_ID_AND_NAME_ONLY}
MAX_DISPLAY_NAME_LENGTH = 512
# One field is allowed a longer display name: on a receipt, Odoo's ``purchase_id`` is a computed link through the receipt's moves and
# its display name was observed at 1036 characters in the test data. A move's purchase-line name (531 characters observed) and product
# name carry descriptions and get the same limit. Still refused above this limit, never trimmed.
FIELD_NAME_LENGTH_LIMITS: dict[tuple[str, str], int] = {("stock.picking", "purchase_id"): 2048, ("stock.move", "purchase_line_id"): 2048,
                                                         ("stock.move", "product_id"): 2048}

# Relations that point at conversation, attachment or personal-data models are never stored.
FORBIDDEN_RELATIONS: frozenset[str] = frozenset({
    "mail.message", "mail.followers", "mail.activity", "mail.thread", "ir.attachment", "hr.employee",
})
# Field types that are never stored.
FORBIDDEN_FIELD_TYPES: frozenset[str] = frozenset({"binary", "html"})
# Always-present technical fields used for ordering and incremental sync (not business data).
TECHNICAL_FIELDS: tuple[str, ...] = ("id", "write_date")


def restrict_relation_value(value: object, max_length: int = MAX_DISPLAY_NAME_LENGTH) -> list | None:
    """Reduce a many2one value to ``[id, display_name]`` or ``None`` (empty). Anything else raises ValueError.

    Odoo returns a many2one as ``[id, "name"]`` or ``False``. Extra entries, nested structures, a non-text name,
    a boolean or non-positive id, or a text longer than MAX_DISPLAY_NAME_LENGTH are refused, never trimmed.
    """
    if value is False or value is None:
        return None
    if isinstance(value, (list, tuple)) and len(value) == 2:
        rec_id, name = value
        if (isinstance(rec_id, int) and not isinstance(rec_id, bool) and rec_id > 0 and isinstance(name, str)
                and len(name) <= max_length):
            return [rec_id, name]
    raise ValueError("A relational value must be [id, display name] or empty.")
