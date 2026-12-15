"""Secure-transport rules for any future connection to Odoo.

There is deliberately no network code here. This module only decides whether an address may be used.
Credentials must never cross plain HTTP, so only ``https`` addresses with a host name are accepted.
"""
from __future__ import annotations

from urllib.parse import urlsplit


class InsecureTransportError(Exception):
    """The address is not allowed for sending credentials. The message never contains the address."""


def require_secure_transport(url: str) -> str:
    if not isinstance(url, str) or not url.strip() or url != url.strip():
        raise InsecureTransportError("The Odoo address is empty or malformed.")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # noqa: B018  - raises ValueError on a bad port
    except ValueError:
        raise InsecureTransportError("The Odoo address is malformed.") from None
    if parts.scheme != "https":
        raise InsecureTransportError(
            "Credentials may only be sent over HTTPS. Plain HTTP is refused; use HTTPS or an "
            "administrator-approved secure tunnel.")
    if not host or parts.username or parts.password:
        raise InsecureTransportError("The Odoo address must name a host and must not embed credentials.")
    return url
