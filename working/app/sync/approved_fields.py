# Odoo Sync allowlist and data-validation rules.
from __future__ import annotations
ALLOWED_MODELS: tuple[str, ...] = ("purchase.order", "project.task", "maintenance.request", "quality.alert", "helpdesk.ticket",)
PURCHASE_ORDER_APPROVED_FIELDS: tuple[str, ...] = ("id", "name", "partner_id", "date_order", "date_planned", "user_id", "state", "amount_total", "currency_id",
    "write_date", "create_date", "company_id",)
RFQ_STATES: tuple[str, ...] = ("draft", "sent")          # shown in Odoo as "RFQ" and "RFQ Sent"
# Models of which only this part is ever read from the beginning; after that only changed records are. The automatic sync never reads one completely.
START_FILTERS: dict[str, list] = {"purchase.order": [["state", "in", list(RFQ_STATES)]]}

APPROVED_FIELDS: dict[str, tuple[str, ...]] = {model: () for model in ALLOWED_MODELS}
APPROVED_FIELDS["purchase.order"] = PURCHASE_ORDER_APPROVED_FIELDS
RECEIPT_MODELS: tuple[str, ...] = ("stock.picking", "stock.move")
RECEIPT_APPROVED_FIELDS: dict[str, tuple[str, ...]] = {
    "stock.picking": ("id", "name", "state", "delayed_count", "scheduled_date", "date_done", "create_date", "origin",
                      "picking_type_id", "picking_type_code", "partner_id", "location_id", "location_dest_id", "user_id",
                      "purchase_id", "sale_id", "backorder_id", "write_date"),
    "stock.move": ("id", "picking_id", "product_id", "product_uom", "product_uom_qty", "quantity", "purchase_line_id", "write_date"),
}
# Relational receipt fields: id and display name only (the relation each one must point at is checked against the live fields).
RECEIPT_ID_AND_NAME_ONLY: dict[str, dict[str, str]] = {
    "stock.picking": {"picking_type_id": "stock.picking.type", "partner_id": "res.partner", "location_id": "stock.location", "location_dest_id": "stock.location",
                      "user_id": "res.users", "purchase_id": "purchase.order", "sale_id": "sale.order",
                      "backorder_id": "stock.picking"},
    "stock.move": {"picking_id": "stock.picking", "product_id": "product.product", "product_uom": "uom.uom",
                   "purchase_line_id": "purchase.order.line"},
}
TRACKED_OPERATION_TYPE = "Incoming QC NEM"
# Operation types whose Ready receipts are tracked, with the company each one belongs to.
TRACKED_OPERATION_COMPANIES = {TRACKED_OPERATION_TYPE: "NEM", "Incoming QC NEI": "NEI"}
NEI_OPERATION_TYPE = "Incoming QC NEI"
PO_RECEIPT_TYPES = ("PO Receipts NEM", "PO Receipts NEI")
GR_OPERATION_TYPE = "PO RETURNS (GR) NEM"
NEI_GR_OPERATION_TYPE = "PO RETURNS (GR) NEI"
NEI_DROPSHIP_TYPE = "Dropship NEI"          # supplier to customer; its type code is "dropship", so the incoming filter does not include it
GR_OPERATION_COMPANIES = {GR_OPERATION_TYPE: "NEM", NEI_GR_OPERATION_TYPE: "NEI"}
# Material Return to Store. NEI's type has the code "incoming" and is read anyway; NEM's has the code "internal", so the filter names that one type and
# its company. Types are identified by name, never by id: another database can use other ids.
NEI_MATERIAL_RETURN_TYPE, NEM_MATERIAL_RETURN_TYPE = "Material Return to Store NEI", "Material Return to Store NEM"
NEM_COMPANY = "NEW ERA MACHINES PVT. LTD."
NEM_MATERIAL_RETURN_NAME = f"NEW ERA MACHINES PRIVATE LIMITED: {NEM_MATERIAL_RETURN_TYPE}"      # the full name, as Odoo shows it on a transfer
MATERIAL_RETURN_COMPANIES = {f"NEW ERA INDUSTRIES: {NEI_MATERIAL_RETURN_TYPE}": "NEI", NEM_MATERIAL_RETURN_NAME: "NEM"}
# Job Work Out: a delivery to a subcontractor, so its type code is "outgoing". Each company has a type of its own, with its own name.
NEM_JOB_WORK_TYPE, NEI_JOB_WORK_TYPE, JOB_WORK_CODE = "NEM- Job Work Out", "NEI- Job Work Out", "outgoing"
NEM_JOB_WORK_NAME = f"NEW ERA MACHINES PRIVATE LIMITED: {NEM_JOB_WORK_TYPE}"
NEI_JOB_WORK_NAME = f"NEW ERA INDUSTRIES: {NEI_JOB_WORK_TYPE}"
JOB_WORK_COMPANIES = {NEM_JOB_WORK_NAME: "NEM", NEI_JOB_WORK_NAME: "NEI"}
NEI_COMPANY = "NEW ERA INDUSTRIES"
CLOSED_STATES = ("done", "cancel")
# Open receipts of exactly these types are shown on the dashboard, so exactly these are re-read by the hourly recheck.
OPEN_RECEIPT_TYPES: tuple[str, ...] = (*PO_RECEIPT_TYPES, *TRACKED_OPERATION_COMPANIES, *GR_OPERATION_COMPANIES, NEI_DROPSHIP_TYPE,
                                      NEI_MATERIAL_RETURN_TYPE, NEM_MATERIAL_RETURN_TYPE, NEM_JOB_WORK_TYPE, NEI_JOB_WORK_TYPE)
# The receipts that are read completely every day. A full read is repeated early only when THIS filter changes (see ``scope_of``).
RECEIPT_BASE_FILTER: list = ["|", "|", "|", "|", "|", ["picking_type_code", "=", "incoming"], ["picking_type_id.name", "=", TRACKED_OPERATION_TYPE],
                             ["picking_type_id.name", "=", NEI_OPERATION_TYPE],
                             ["picking_type_id.name", "=", GR_OPERATION_TYPE], ["picking_type_id.name", "=", NEI_GR_OPERATION_TYPE],
                             ["picking_type_id.name", "=", NEI_DROPSHIP_TYPE]]
# One operation type that was added later: its old orders are read once by a small read of their own, which sends only these conditions and an id.
BACKFILL_FILTERS: dict[str, list] = {
    "stock.picking": [["picking_type_id.name", "=", NEM_MATERIAL_RETURN_TYPE], ["company_id.name", "=", NEM_COMPANY]]}
# What every record of that read must say about itself. The company is asked for only to compare it here; it is not stored.
BACKFILL_RECORDS: dict[str, dict[str, str]] = {"stock.picking": {"picking_type_id": NEM_MATERIAL_RETURN_NAME, "company_id": NEM_COMPANY}}
BACKFILL_CHECK_FIELDS: dict[str, dict[str, str]] = {"stock.picking": {"company_id": "res.company"}}
# Job Work Out was added later too. Each company has a small first read of its own, which takes only the transfers that are still open; the finished
# ones are never read. The two reads know nothing of each other: when one fails, the other is not affected.
JOB_WORK_TYPE_FILTER: list = [["picking_type_id.name", "=", NEM_JOB_WORK_TYPE], ["company_id.name", "=", NEM_COMPANY], ["picking_type_code", "=", JOB_WORK_CODE]]
NEI_JOB_WORK_TYPE_FILTER: list = [["picking_type_id.name", "=", NEI_JOB_WORK_TYPE], ["company_id.name", "=", NEI_COMPANY], ["picking_type_code", "=", JOB_WORK_CODE]]
NOT_CLOSED: list = [["state", "!=", state] for state in CLOSED_STATES]
JOB_WORK_FILTERS: dict[str, list] = {"stock.picking": [*JOB_WORK_TYPE_FILTER, *NOT_CLOSED]}
NEI_JOB_WORK_FILTERS: dict[str, list] = {"stock.picking": [*NEI_JOB_WORK_TYPE_FILTER, *NOT_CLOSED]}
JOB_WORK_RECORDS: dict[str, dict[str, str]] = {"stock.picking": {"picking_type_id": NEM_JOB_WORK_NAME, "company_id": NEM_COMPANY}}
NEI_JOB_WORK_RECORDS: dict[str, dict[str, str]] = {"stock.picking": {"picking_type_id": NEI_JOB_WORK_NAME, "company_id": NEI_COMPANY}}
# From then on every change of an open transfer is read, also the one that finishes it. What was finished before this moment (UTC) stays unread,
# in the daily full read as well.
JOB_WORK_SINCE = "2026-12-31 00:00:00"
RECEIPT_DOMAIN_FILTERS: dict[str, list] = {
    "stock.picking": ["|", "|", "|", *RECEIPT_BASE_FILTER, "&", *BACKFILL_FILTERS["stock.picking"],
                      "&", "&", "&", *JOB_WORK_TYPE_FILTER, "|", "&", *NOT_CLOSED, ["write_date", ">=", JOB_WORK_SINCE],
                      "&", "&", "&", *NEI_JOB_WORK_TYPE_FILTER, "|", "&", *NOT_CLOSED, ["write_date", ">=", JOB_WORK_SINCE]],
    "stock.move": ["|", "|", "|", ["picking_id.picking_type_code", "=", "incoming"],
                   ["picking_id.picking_type_id.name", "=", TRACKED_OPERATION_TYPE],
                   ["picking_id.picking_type_id.name", "=", NEI_OPERATION_TYPE],
                   ["picking_id.picking_type_id.name", "=", NEI_DROPSHIP_TYPE]],
}
QUALITY_MODELS: tuple[str, ...] = ("quality.alert.stage", "quality.alert")
QUALITY_APPROVED_FIELDS: dict[str, tuple[str, ...]] = {
    "quality.alert.stage": ("id", "name", "sequence", "done", "write_date"),
    "quality.alert": ("id", "name", "stage_id", "picking_id", "product_id", "team_id", "company_id", "create_date", "duration_tracking",
                      "write_date"),
}
QUALITY_ID_AND_NAME_ONLY: dict[str, dict[str, str]] = {"quality.alert": {"stage_id": "quality.alert.stage", "picking_id": "stock.picking", "product_id": "product.product",
                      "team_id": "quality.alert.team", "company_id": "res.company"},}
QUALITY_COMPANY = "NEW ERA MACHINES PVT. LTD."
NEI_QUALITY_COMPANY = NEI_COMPANY
# The exact company names on quality alerts, and the label shown for each.
QUALITY_COMPANIES = {QUALITY_COMPANY: "NEM", NEI_QUALITY_COMPANY: "NEI"}
QUALITY_TEAM = "Incoming Quality Alerts"
QUALITY_DOMAIN_FILTERS: dict[str, list] = {"quality.alert": ["|", ["company_id.name", "=", QUALITY_COMPANY], ["company_id.name", "=", NEI_QUALITY_COMPANY], ["team_id.name", "=", QUALITY_TEAM]],}
JSON_FIELDS: frozenset[tuple[str, str]] = frozenset({("quality.alert", "duration_tracking"), ("project.task", "duration_tracking")})
MAX_JSON_ENTRIES = 64
MAX_JSON_SECONDS = 10 * 365 * 86_400
# Models whose stale records may be reconciled (stage definitions never are: a lost one would unhide Solved alerts).
RECONCILE_MODELS: tuple[str, ...] = ("stock.picking", "stock.move", "quality.alert")
# Project Stage Aging. Projects and shared stages are small lists and are read completely; of the tasks only the pending ones are, and after that only changes.
# Archived projects and tasks are asked for too, so that one that is archived leaves the dashboard. Personal to-dos have no project and are never read.
PROJECT, TASK_STAGE, TASK = "project.project", "project.task.type", "project.task"
PROJECT_MODELS: tuple[str, ...] = (PROJECT, TASK_STAGE, TASK)
PENDING_TASK_STATES: tuple[str, ...] = ("01_in_progress", "02_changes_requested", "03_approved", "04_waiting_normal")      # all but Done and Canceled
PROJECT_APPROVED_FIELDS: dict[str, tuple[str, ...]] = {
    PROJECT: ("id", "name", "company_id", "stage_id", "active", "is_internal_project", "write_date"),
    TASK_STAGE: ("id", "name", "sequence", "write_date"),
    TASK: ("id", "name", "project_id", "stage_id", "state", "parent_id", "active", "portal_user_names", "create_date", "date_last_stage_update",
           "duration_tracking", "write_date"),      # portal_user_names: the names in "Assigned To", without access to the user records
}
PROJECT_ID_AND_NAME_ONLY: dict[str, dict[str, str]] = {PROJECT: {"company_id": "res.company", "stage_id": "project.project.stage"},
                                                       TASK: {"project_id": PROJECT, "stage_id": TASK_STAGE, "parent_id": TASK}}
# Odoo keeps the names of projects and stages once per language. Without a language it gives the base names, which nobody sees any more since the projects were
# renamed in the only active language of the company. So these three models, and no other, are read in that language.
NAME_CONTEXT: dict[str, dict] = {m: {"lang": "en_IN"} for m in PROJECT_MODELS}
PROJECT_DOMAIN_FILTERS: dict[str, list] = {PROJECT: [["active", "in", [True, False]]], TASK_STAGE: [["user_id", "=", False]],
                                           TASK: [["project_id", "!=", False], ["active", "in", [True, False]]]}
PENDING_TASKS: list = [["project_id", "!=", False], ["state", "in", list(PENDING_TASK_STATES)]]
SYNC_MODELS: tuple[str, ...] = ALLOWED_MODELS + RECEIPT_MODELS + ("quality.alert.stage", PROJECT, TASK_STAGE)
SYNC_APPROVED_FIELDS: dict[str, tuple[str, ...]] = {**APPROVED_FIELDS, **RECEIPT_APPROVED_FIELDS, **QUALITY_APPROVED_FIELDS, **PROJECT_APPROVED_FIELDS}
SYNC_DOMAIN_FILTERS: dict[str, list] = {**RECEIPT_DOMAIN_FILTERS, **QUALITY_DOMAIN_FILTERS, **PROJECT_DOMAIN_FILTERS}
SCOPE_FILTERS: dict[str, list] = {**SYNC_DOMAIN_FILTERS, "stock.picking": RECEIPT_BASE_FILTER}
ID_AND_NAME_ONLY: dict[str, dict[str, str]] = {"purchase.order": {"partner_id": "res.partner", "user_id": "res.users", "currency_id": "res.currency", "company_id": "res.company"},}
SYNC_ID_AND_NAME_ONLY: dict[str, dict[str, str]] = {**ID_AND_NAME_ONLY, **RECEIPT_ID_AND_NAME_ONLY, **QUALITY_ID_AND_NAME_ONLY, **PROJECT_ID_AND_NAME_ONLY}
MAX_DISPLAY_NAME_LENGTH = 512
FIELD_NAME_LENGTH_LIMITS: dict[tuple[str, str], int] = {("stock.picking", "purchase_id"): 2048, ("stock.move", "purchase_line_id"): 2048,("stock.move", "product_id"): 2048, ("project.task", "parent_id"): 2048}
FORBIDDEN_RELATIONS: frozenset[str] = frozenset({"mail.message", "mail.followers", "mail.activity", "mail.thread", "ir.attachment", "hr.employee",})
FORBIDDEN_FIELD_TYPES: frozenset[str] = frozenset({"binary", "html"})
TECHNICAL_FIELDS: tuple[str, ...] = ("id", "write_date")

def restrict_relation_value(value: object, max_length: int = MAX_DISPLAY_NAME_LENGTH) -> list | None:
    if value is False or value is None:
        return None
    if isinstance(value, (list, tuple)) and len(value) == 2:
        rec_id, name = value
        if (isinstance(rec_id, int) and not isinstance(rec_id, bool) and rec_id > 0 and isinstance(name, str)
                and len(name) <= max_length):
            return [rec_id, name]
    raise ValueError("A relational value must be [id, display name] or empty.")

def restrict_json_value(value: object) -> dict | None:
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