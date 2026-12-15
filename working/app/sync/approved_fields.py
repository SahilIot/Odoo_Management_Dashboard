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

# Relational fields that may only ever hold a record id and its display name: [id, "display name"] or empty.
# Maps model -> {field: the only relation it may point at}. Nothing else about the related record is kept.
ID_AND_NAME_ONLY: dict[str, dict[str, str]] = {
    "purchase.order": {"partner_id": "res.partner", "user_id": "res.users", "currency_id": "res.currency"},
}
MAX_DISPLAY_NAME_LENGTH = 512

# Relations that point at conversation, attachment or personal-data models are never stored.
FORBIDDEN_RELATIONS: frozenset[str] = frozenset({
    "mail.message", "mail.followers", "mail.activity", "mail.thread", "ir.attachment", "hr.employee",
})
# Field types that are never stored.
FORBIDDEN_FIELD_TYPES: frozenset[str] = frozenset({"binary", "html"})
# Always-present technical fields used for ordering and incremental sync (not business data).
TECHNICAL_FIELDS: tuple[str, ...] = ("id", "write_date")


def restrict_relation_value(value: object) -> list | None:
    """Reduce a many2one value to ``[id, display_name]`` or ``None`` (empty). Anything else raises ValueError.

    Odoo returns a many2one as ``[id, "name"]`` or ``False``. Extra entries, nested structures, a non-text name,
    a boolean or non-positive id, or a text longer than MAX_DISPLAY_NAME_LENGTH are refused, never trimmed.
    """
    if value is False or value is None:
        return None
    if isinstance(value, (list, tuple)) and len(value) == 2:
        rec_id, name = value
        if (isinstance(rec_id, int) and not isinstance(rec_id, bool) and rec_id > 0 and isinstance(name, str)
                and len(name) <= MAX_DISPLAY_NAME_LENGTH):
            return [rec_id, name]
    raise ValueError("A relational value must be [id, display name] or empty.")
