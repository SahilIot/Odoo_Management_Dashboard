# Odoo record links, supplier names,purchase-order references and receipt IDs.
from __future__ import annotations
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from desktop.api.errors import UnexpectedResponse
from desktop.api.models import _mapping, _need

RECEIPT_MODEL = "stock.picking"
ALERT_MODEL = "quality.alert"
ORDER_MODEL = "purchase.order"
TASK_MODEL = "project.task"
LINKABLE_MODELS = (RECEIPT_MODEL, ALERT_MODEL, ORDER_MODEL, TASK_MODEL)       # the only record types the desktop will ever open in the source system
MAX_ID = 2_147_483_647
LINK_UNAVAILABLE_TEXT = "This link could not be verified, so it is disabled."

def _is_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_ID

def validate_record_link(url: Any, record_id: Any, base: Any, model: str = RECEIPT_MODEL) -> str | None:
    if model not in LINKABLE_MODELS:
        return None
    if not (isinstance(url, str) and isinstance(base, str) and _is_id(record_id)) or len(url) > 400 or len(base) > 200:
        return None
    if any(ch.isspace() or ord(ch) < 33 or ord(ch) > 126 for ch in url + base):
        return None
    try:
        link, root = urlsplit(url), urlsplit(base)
        link_port, root_port = link.port, root.port
    except ValueError:
        return None
    if root.scheme not in ("http", "https") or not root.hostname or root.path not in ("", "/") or root.query or root.fragment:
        return None
    if root.username is not None or link.username is not None or "@" in link.netloc or "@" in root.netloc:
        return None
    if (link.scheme, (link.hostname or "").lower(), link_port) != (root.scheme, root.hostname.lower(), root_port):
        return None
    if link.path != "/web" or link.query != "" or link.fragment != f"id={record_id}&model={model}&view_type=form":
        return None
    return url

@dataclass(frozen=True)
class LinkInfo:
    configured: bool
    base: str | None
    message: str | None

def _count(d, key: str) -> int:
    value = _need(d, key, int)
    if value < 0:
        raise UnexpectedResponse()
    return value

def _name(d, key: str) -> str | None:
    ref = d.get(key)
    if ref is None:
        return None
    ref = _mapping(ref)
    _need(ref, "id", int)
    return _need(ref, "name", str)

def parse_link_info(data: Any) -> LinkInfo:
    d = _mapping(data)
    return LinkInfo(_need(d, "configured", bool), _need(d, "base", str, optional=True), _need(d, "message", str, optional=True))