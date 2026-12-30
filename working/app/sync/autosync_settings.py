# Settings of the automatic Odoo sync. They are read from the process environment by the launcher and used by the backend only.
from __future__ import annotations
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import urlsplit
from app.config import TEST_ODOO_URL
from app.core.settings import ENV_DEVELOPMENT, VAR_ENV

VAR_ENABLED = "ODOO_AUTO_SYNC_ENABLED"
VAR_URL, VAR_DATABASE = "ODOO_SYNC_URL", "ODOO_SYNC_DATABASE"
VAR_ALLOW_HTTP = "ODOO_SYNC_ALLOW_HTTP_TEST"          # plain HTTP is unencrypted: only on this explicit request, only for the TEST server
VAR_USER_ID, VAR_API_KEY, VAR_CA_FILE = "ODOO_SYNC_USER_ID", "ODOO_SYNC_API_KEY", "ODOO_SYNC_CA_FILE"
TEST_DATABASE = "newera_staging_23_12_26"  # automatic sync is for this one database; production is refused
MAX_UID = 2_147_483_647
# name -> (field, default, smallest, largest)
_NUMBERS = {
    "ODOO_SYNC_INTERVAL_SECONDS": ("interval_seconds", 300, 60, 3600),
    "ODOO_OPEN_RECEIPTS_INTERVAL_SECONDS": ("open_receipts_seconds", 3600, 600, 86_400),
    "ODOO_FULL_RECONCILIATION_INTERVAL_SECONDS": ("full_seconds", 86_400, 21_600, 604_800),
    "ODOO_SESSION_IDLE_TIMEOUT_SECONDS": ("idle_seconds", 120, 90, 900),        # the desktop reports every 30 seconds
    "ODOO_SYNC_INITIAL_DELAY_SECONDS": ("initial_delay_seconds", 0, 0, 600),
    "ODOO_SYNC_BATCH_SIZE": ("batch_size", 50, 1, 200),
}
VARIABLES = frozenset({VAR_ENABLED, VAR_URL, VAR_ALLOW_HTTP, VAR_DATABASE, VAR_USER_ID, VAR_API_KEY, VAR_CA_FILE, *_NUMBERS})
_HOST = re.compile(r"[A-Za-z0-9.-]{1,253}|\[[0-9A-Fa-f:]{2,39}\]")

@dataclass(frozen=True)
class AutoSyncSettings:
    enabled: bool = False
    problem: str | None = None             # why it stays off although it was switched on; fixed text, never a value
    url: str | None = None
    database: str | None = field(default=None, repr=False)
    user_id: int | None = field(default=None, repr=False)
    api_key: str | None = field(default=None, repr=False)
    ca_file: str | None = field(default=None, repr=False)
    plain_http: bool = False               # true only for the permitted TEST address without TLS
    interval_seconds: int = 300
    open_receipts_seconds: int = 3600
    full_seconds: int = 86_400
    idle_seconds: int = 120
    initial_delay_seconds: int = 0
    batch_size: int = 50
    daily_check: bool = True               # false only through the launcher option --no-daily-check; no variable can set it

    @property
    def ready(self) -> bool:
        return self.enabled and self.problem is None

    @property
    def interval(self) -> timedelta:
        return timedelta(seconds=self.interval_seconds)

    @property
    def open_receipts_interval(self) -> timedelta:
        return timedelta(seconds=self.open_receipts_seconds)

    @property
    def full_interval(self) -> timedelta:
        return timedelta(seconds=self.full_seconds)

    @property
    def idle_timeout(self) -> timedelta:
        return timedelta(seconds=self.idle_seconds)

    @property
    def stale_after(self) -> timedelta:
        return self.interval + max(self.interval / 2, timedelta(minutes=2))

class _Problem(Exception):
    pass

def refused_outside_test() -> AutoSyncSettings:
    return AutoSyncSettings(enabled=True, problem="Automatic sync is only available for the TEST environment.")   # holds no key

def _base(value: str, allow_http: bool) -> str:
    bad = _Problem(f"{VAR_URL} must be https://host[:port] with nothing after it.")
    if not value or len(value) > 200 or any(ch.isspace() or ord(ch) < 33 or ord(ch) > 126 for ch in value):
        raise bad
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise bad from None
    scheme = parts.scheme.lower()
    if scheme == "http" and not allow_http:
        raise _Problem(f"{VAR_URL} uses plain HTTP. Automatic sync only works over HTTPS, unless {VAR_ALLOW_HTTP}=true permits the TEST server.")
    shown = f"[{host}]" if host and ":" in host else host
    if (scheme not in ("https", "http") or not shown or not _HOST.fullmatch(shown) or parts.path not in ("", "/") or parts.query or parts.fragment
            or "@" in parts.netloc or (port is not None and not 1 <= port <= 65535)):
        raise bad
    base = f"{scheme}://{shown}" + (f":{port}" if port is not None else "")
    if scheme == "http" and base != TEST_ODOO_URL:
        raise _Problem(f"{VAR_URL} uses plain HTTP for a server that is not the approved Odoo TEST server.")
    return base

def _whole(name: str, raw: str, low: int, high: int) -> int:
    if not (raw.isascii() and raw.isdigit() and len(raw) <= 10 and low <= int(raw) <= high):
        raise _Problem(f"{name} must be a whole number from {low} to {high}.")
    return int(raw)

def load(values: Mapping[str, str], *, test_backend: bool = True) -> AutoSyncSettings:
    def get(name: str) -> str:
        value = values.get(name)
        return value.strip() if isinstance(value, str) else ""

    switch = get(VAR_ENABLED).lower()
    if switch in ("", "false"):
        return AutoSyncSettings()
    try:
        if switch != "true":
            raise _Problem(f"{VAR_ENABLED} must be true or false.")
        if not test_backend:
            return refused_outside_test()
        if values.get(VAR_ENV) != ENV_DEVELOPMENT:     # the dashboard reads a missing value as development; the sync does not
            raise _Problem(f"Automatic sync needs {VAR_ENV}={ENV_DEVELOPMENT} to be set explicitly.")
        unknown = sorted(n for n in values if isinstance(n, str) and n.startswith(("ODOO_SYNC_", "ODOO_AUTO_SYNC_")) and n not in VARIABLES)
        if unknown:
            raise _Problem("Unknown setting name(s): " + ", ".join(unknown) + ".")
        numbers = {attr: _whole(name, get(name), low, high) if get(name) else default for name, (attr, default, low, high) in _NUMBERS.items()}
        missing = [n for n in (VAR_URL, VAR_DATABASE, VAR_USER_ID, VAR_API_KEY) if not get(n)]
        if missing:
            raise _Problem("Not set: " + ", ".join(missing) + ".")
        allow = get(VAR_ALLOW_HTTP).lower()
        if allow not in ("", "false", "true"):
            raise _Problem(f"{VAR_ALLOW_HTTP} must be true or false.")
        url = _base(get(VAR_URL), allow == "true")
        if get(VAR_DATABASE) != TEST_DATABASE:
            raise _Problem(f"{VAR_DATABASE} must be the TEST database {TEST_DATABASE}.")
        user_id = _whole(VAR_USER_ID, get(VAR_USER_ID), 1, MAX_UID)
        key = get(VAR_API_KEY)
        if len(key) > 512 or not key.isprintable():
            raise _Problem(f"{VAR_API_KEY} is not a valid key.")
        ca_file = get(VAR_CA_FILE) or None
        if ca_file is not None and (not ca_file.startswith("/") or ".." in ca_file.split("/") or not ca_file.isprintable()):
            raise _Problem(f"{VAR_CA_FILE} must be an absolute path.")
    except _Problem as exc:
        return AutoSyncSettings(enabled=True, problem=str(exc))
    return AutoSyncSettings(enabled=True, url=url, database=TEST_DATABASE, user_id=user_id, api_key=key, ca_file=ca_file,
                            plain_http=url.startswith("http:"), **numbers)
