"""Backend address handling. Only loopback addresses are accepted (this phase talks to a local backend)."""
from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

DEFAULT_BACKEND_URL = "http://127.0.0.1:8000"
LOOPBACK_NAMES = ("localhost",)


class BackendUrlError(ValueError):
    """The message never contains the rejected address."""


def is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    host = host.strip("[]").lower()
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_backend_url(url: object) -> str:
    """Returns the normalised base address (no trailing slash) or raises BackendUrlError."""
    if not isinstance(url, str) or not url or len(url) > 200 or any(c.isspace() or ord(c) < 32 for c in url):
        raise BackendUrlError("The backend address is not valid.")
    try:
        parts = urlsplit(url)
        port = parts.port
        host = parts.hostname
    except ValueError:
        raise BackendUrlError("The backend address is not valid.") from None
    if parts.scheme not in ("http", "https"):
        raise BackendUrlError("The backend address must start with http:// or https://.")
    if "@" in parts.netloc or parts.username or parts.password:
        raise BackendUrlError("The backend address must not contain credentials.")
    if parts.path not in ("", "/") or parts.query or parts.fragment or ";" in url:
        raise BackendUrlError("The backend address must be just scheme, host and port.")
    if not is_loopback_host(host):
        raise BackendUrlError("Only a loopback backend address (127.0.0.1, localhost or ::1) is allowed in this version.")
    if port is not None and not 1 <= port <= 65535:
        raise BackendUrlError("The backend port is not valid.")
    shown_host = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{shown_host}" + (f":{port}" if port else "")
