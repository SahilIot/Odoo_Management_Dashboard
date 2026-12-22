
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
                      "picking_type_id", "picking_type_code", "partner_id", "location_id", "location_dest_id", "user_id",
                      "purchase_id", "write_date"),
    "stock.move": ("id", "picking_id", "product_id", "product_uom", "product_uom_qty", "quantity", "purchase_line_id"),
}
# Relational receipt fields: id and display name only (the relation each one must point at is checked against the live fields).
RECEIPT_ID_AND_NAME_ONLY: dict[str, dict[str, str]] = {
    "stock.picking": {"picking_type_id": "stock.picking.type", "partner_id": "res.partner", "location_id": "stock.location", "location_dest_id": "stock.location",
                      "user_id": "res.users", "purchase_id": "purchase.order"},
    "stock.move": {"picking_id": "stock.picking", "product_id": "product.product", "product_uom": "uom.uom",
                   "purchase_line_id": "purchase.order.line"},
}
# The ONLY record filter a receipt read may carry besides the id / write-date paging cursor: incoming operations, plus the one
# operation type the Incoming QC NEM section tracks (its operation code is "internal", so the code filter alone would miss it).
# Moves are selected through their receipt. Every term is plain text, so the filter is easy to validate exactly. Anything else is
# refused by the provider. ``picking_type_id.name`` is the standard operation-type name field (not yet confirmed on the test server).
TRACKED_OPERATION_TYPE = "Incoming QC NEM"
# The Goods Receipt (GR) entries are the pickings of the operation type "PO RETURNS (GR) NEM" (seen in the Odoo Inventory overview, 2026-12-22);
# they are not "incoming" operations, so the type name is added to the fixed picking filter (stock.move is unchanged).
GR_OPERATION_TYPE = "PO RETURNS (GR) NEM"
RECEIPT_DOMAIN_FILTERS: dict[str, list] = {
    "stock.picking": ["|", "|", ["picking_type_code", "=", "incoming"], ["picking_type_id.name", "=", TRACKED_OPERATION_TYPE],
                      ["picking_type_id.name", "=", GR_OPERATION_TYPE]],
    "stock.move": ["|", ["picking_id.picking_type_code", "=", "incoming"],
                   ["picking_id.picking_type_id.name", "=", TRACKED_OPERATION_TYPE]],
}

# ---- Incoming QC NEM stage aging (owner-approved after the Quality Alert investigation, 2026-12-22) ------------------------------
# Quality Alerts of the company "NEW ERA MACHINES PVT. LTD." and the team "Incoming Quality Alerts", plus the stage list (to know which
# stage closes an alert). Names were verified with fields_get on the test server. ``duration_tracking`` is Odoo's own computed
# "Status time" (a JSON object: stage id -> seconds spent in that stage, the current stage counted up to the moment of the read).
# It is read-only, not stored by Odoo, and is the only source of historical stage time because the tracking history itself is not
# readable by the dashboard account. Relations keep to id and display name. ``quality.alert`` stays in ALLOWED_MODELS (department
# models) with its EMPTY department list; these lists apply only to the synchroniser's combined SYNC_* views.
QUALITY_MODELS: tuple[str, ...] = ("quality.alert.stage", "quality.alert")
QUALITY_APPROVED_FIELDS: dict[str, tuple[str, ...]] = {
    "quality.alert.stage": ("id", "name", "sequence", "done", "write_date"),
    "quality.alert": ("id", "name", "stage_id", "picking_id", "product_id", "team_id", "company_id", "create_date", "duration_tracking",
                      "write_date"),
}
QUALITY_ID_AND_NAME_ONLY: dict[str, dict[str, str]] = {
    "quality.alert": {"stage_id": "quality.alert.stage", "picking_id": "stock.picking", "product_id": "product.product",
                      "team_id": "quality.alert.team", "company_id": "res.company"},
}
QUALITY_COMPANY = "NEW ERA MACHINES PVT. LTD."
QUALITY_TEAM = "Incoming Quality Alerts"
QUALITY_DOMAIN_FILTERS: dict[str, list] = {
    "quality.alert": [["company_id.name", "=", QUALITY_COMPANY], ["team_id.name", "=", QUALITY_TEAM]],
}
# The only non-scalar stored field: a JSON object whose keys are whole-number stage ids (as text) and whose values are non-negative
# numbers of seconds. Anything else is refused by the provider.
JSON_FIELDS: frozenset[tuple[str, str]] = frozenset({("quality.alert", "duration_tracking")})
MAX_JSON_ENTRIES = 64
MAX_JSON_SECONDS = 10 * 365 * 86_400

SYNC_MODELS: tuple[str, ...] = ALLOWED_MODELS + RECEIPT_MODELS + ("quality.alert.stage",)
SYNC_APPROVED_FIELDS: dict[str, tuple[str, ...]] = {**APPROVED_FIELDS, **RECEIPT_APPROVED_FIELDS, **QUALITY_APPROVED_FIELDS}
SYNC_DOMAIN_FILTERS: dict[str, list] = {**RECEIPT_DOMAIN_FILTERS, **QUALITY_DOMAIN_FILTERS}

# Relational fields that may only ever hold a record id and its display name: [id, "display name"] or empty.
# Maps model -> {field: the only relation it may point at}. Nothing else about the related record is kept.
ID_AND_NAME_ONLY: dict[str, dict[str, str]] = {
    "purchase.order": {"partner_id": "res.partner", "user_id": "res.users", "currency_id": "res.currency"},
}
SYNC_ID_AND_NAME_ONLY: dict[str, dict[str, str]] = {**ID_AND_NAME_ONLY, **RECEIPT_ID_AND_NAME_ONLY, **QUALITY_ID_AND_NAME_ONLY}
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


def restrict_json_value(value: object) -> dict | None:
    """Reduce a "Status time" value to ``{"<stage id>": seconds}`` or ``None`` (empty). Anything else raises ValueError.

    Odoo may return the object itself or its JSON text; keys must be whole-number ids (as text), values non-negative finite numbers
    (never booleans), at most MAX_JSON_ENTRIES entries. Nothing is trimmed: a malformed value is refused.
    """
    import json
    import math
    if value is False or value is None:
        return None
    if isinstance(value, str):
        if len(value) > 4096:
            raise ValueError("The JSON value is too long.")
        try:
            value = json.loads(value)
        except ValueError:
            raise ValueError("The JSON value is not valid.") from None
    if not isinstance(value, dict) or len(value) > MAX_JSON_ENTRIES:
        raise ValueError("A status-time value must be a small JSON object.")
    out: dict[str, float | int] = {}
    for key, seconds in value.items():
        if not (isinstance(key, str) and key.isascii() and key.isdigit() and len(key) <= 10):
            raise ValueError("A status-time key must be a stage id.")
        if (isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds)
                or seconds < 0 or seconds > MAX_JSON_SECONDS):
            raise ValueError("A status-time value must be a non-negative number of seconds.")
        out[key] = seconds
    return out
