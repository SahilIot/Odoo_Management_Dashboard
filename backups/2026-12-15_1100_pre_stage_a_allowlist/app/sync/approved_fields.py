"""Per-model lists of fields the owner has approved for storage.

Every list is EMPTY on purpose. Field names are not assumed: they are discovered through the read-only
metadata call and then approved by the owner. While a list is empty, nothing is stored for that model
and a sync run for it fails with a clear message instead of guessing.
"""
from __future__ import annotations

ALLOWED_MODELS: tuple[str, ...] = (
    "purchase.order", "project.task", "maintenance.request", "quality.alert", "helpdesk.ticket",
)

APPROVED_FIELDS: dict[str, tuple[str, ...]] = {model: () for model in ALLOWED_MODELS}

# Relations that point at conversation, attachment or personal-data models are never stored.
FORBIDDEN_RELATIONS: frozenset[str] = frozenset({
    "mail.message", "mail.followers", "mail.activity", "mail.thread", "ir.attachment", "hr.employee",
})
# Field types that are never stored.
FORBIDDEN_FIELD_TYPES: frozenset[str] = frozenset({"binary", "html"})
# Always-present technical fields used for ordering and incremental sync (not business data).
TECHNICAL_FIELDS: tuple[str, ...] = ("id", "write_date")
