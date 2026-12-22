
from __future__ import annotations

from app.config import ConfigError
from app.core.settings import validate_web_link_base
from app.purchases.rules import valid_record_id

MODEL = "purchase.order"
LINK_NOT_CONFIGURED = "The Odoo web address is not configured (set DASHBOARD_ODOO_WEB_URL), so links are disabled."


def build_purchase_url(base: str | None, record_id: object) -> str | None:
    """The record URL, or None when the base is missing/invalid or the id is not a positive integer."""
    if base is None or not valid_record_id(record_id):
        return None
    try:
        clean = validate_web_link_base(base)
    except ConfigError:
        return None
    return f"{clean}/web#id={record_id}&model={MODEL}&view_type=form"


RECEIPT_MODEL = "stock.picking"


def build_receipt_url(base: str | None, record_id: object) -> str | None:
    """The Odoo 17 record URL of one goods receipt: ``<base>/web#id=<id>&model=stock.picking&view_type=form``.

    Same rules as ``build_purchase_url``: only a validated positive integer id, the fixed model and the configured base."""
    if base is None or not valid_record_id(record_id):
        return None
    try:
        clean = validate_web_link_base(base)
    except ConfigError:
        return None
    return f"{clean}/web#id={record_id}&model={RECEIPT_MODEL}&view_type=form"


ALERT_MODEL = "quality.alert"


def build_alert_url(base: str | None, record_id: object) -> str | None:
    """The Odoo 17 record URL of one quality alert: ``<base>/web#id=<id>&model=quality.alert&view_type=form`` (same rules as the others)."""
    if base is None or not valid_record_id(record_id):
        return None
    try:
        clean = validate_web_link_base(base)
    except ConfigError:
        return None
    return f"{clean}/web#id={record_id}&model={ALERT_MODEL}&view_type=form"
