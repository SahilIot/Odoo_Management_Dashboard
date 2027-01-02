# Odoo record - link builder.
from __future__ import annotations
from app.config import ConfigError
from app.core.settings import validate_web_link_base
from app.purchases.rules import valid_record_id

MODEL = "purchase.order"
LINK_NOT_CONFIGURED = "The Odoo web address is not configured (set DASHBOARD_ODOO_WEB_URL), so links are disabled."

def _record_url(base: str | None, model: str, record_id: object) -> str | None:
    if base is None or not valid_record_id(record_id):
        return None
    try:
        clean = validate_web_link_base(base)
    except ConfigError:
        return None
    return f"{clean}/web#id={record_id}&model={model}&view_type=form"

def build_purchase_url(base: str | None, record_id: object) -> str | None:
    return _record_url(base, MODEL, record_id)

RECEIPT_MODEL = "stock.picking"

def build_receipt_url(base: str | None, record_id: object) -> str | None:
    return _record_url(base, RECEIPT_MODEL, record_id)

ALERT_MODEL = "quality.alert"
TASK_MODEL = "project.task"

def build_task_url(base: str | None, record_id: object) -> str | None:
    return _record_url(base, TASK_MODEL, record_id)

def build_alert_url(base: str | None, record_id: object) -> str | None:
    return _record_url(base, ALERT_MODEL, record_id)