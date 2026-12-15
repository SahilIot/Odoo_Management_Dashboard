"""Configuration for the local-only prototype.

The bind address is fixed to the loopback interface. Settings come only from environment variables;
nothing here reads a .env file, contacts Odoo or prints a secret.

Odoo environments
-----------------
ODOO_ENV must be set explicitly to ``test`` or ``production``. Each environment has its own
variables and only the selected environment's variables are used:

    test        ODOO_TEST_URL (optional, must equal the fixed test address), ODOO_TEST_DB,
                ODOO_TEST_USERNAME, ODOO_TEST_PASSWORD
    production  ODOO_PROD_URL (required, https only), ODOO_PROD_DB, ODOO_PROD_USERNAME,
                ODOO_PROD_PASSWORD

Plain HTTP is accepted only for ``test``. Credentials of the other environment must not be present
in the process environment, so they cannot be used by mistake. The old generic variables
(ODOO_URL, ODOO_DB, ODOO_USERNAME, ODOO_PASSWORD) are refused as ambiguous.
"""
from __future__ import annotations

import ipaddress
import os
import socket
from dataclasses import dataclass, field
from urllib.parse import urlparse

BIND_HOST = "127.0.0.1"
DEFAULT_PORT = 8000

ENV_TEST = "test"
ENV_PRODUCTION = "production"
ENVIRONMENTS = (ENV_TEST, ENV_PRODUCTION)

# The one test server (company internal network, plain HTTP, development and testing only).
TEST_ODOO_URL = "http://192.168.1.4:8080"

_LEGACY_VARS = ("ODOO_URL", "ODOO_DB", "ODOO_USERNAME", "ODOO_PASSWORD")
_PREFIX = {ENV_TEST: "ODOO_TEST_", ENV_PRODUCTION: "ODOO_PROD_"}
_CREDENTIAL_SUFFIXES = ("DB", "USERNAME", "PASSWORD")


class ConfigError(Exception):
    """Configuration is invalid. The message never contains a secret or a URL."""


def assert_loopback(host: str) -> str:
    """Refuse any bind address other than 127.0.0.1 (the API must not reach the office network)."""
    if host != BIND_HOST:
        raise ConfigError(f"The API may bind only to {BIND_HOST}, not {host!r}.")
    return host


def _clean(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None


def _normalized_ip(host: str):
    """Return the host as an IP address object if it is ANY notation of an IPv4/IPv6 address, else None.

    Besides the usual dotted form this understands the legacy forms that operating-system resolvers
    accept (decimal 3232235780, hex 0xC0A80104, octal/zero-padded 192.168.001.004, short 192.168.260)
    and IPv4-mapped IPv6 (::ffff:192.168.1.4). Pure parsing: nothing is resolved, no network is used.
    """
    bare = host.strip("[]")
    try:
        ip = ipaddress.ip_address(bare)
    except ValueError:
        try:
            ip = ipaddress.IPv4Address(socket.inet_aton(bare))
        except (OSError, ValueError):
            return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip


def _same_host_as_test_server(host: str) -> bool:
    test_host = urlparse(TEST_ODOO_URL).hostname or ""
    if host == test_host:
        return True
    ip, test_ip = _normalized_ip(host), _normalized_ip(test_host)
    return ip is not None and test_ip is not None and ip == test_ip


def validate_url_for_environment(environment: str, url: str | None) -> str:
    """Return the canonical base URL for this environment, or raise ConfigError (fixed messages only).

    Canonical form: lower-case scheme and host, no trailing dot or slash, no default decoration.
    """
    if environment not in ENVIRONMENTS:
        raise ConfigError("ODOO_ENV must be exactly 'test' or 'production'.")
    if not url or not isinstance(url, str):
        raise ConfigError("The production URL (ODOO_PROD_URL) is missing." if environment == ENV_PRODUCTION
                          else "The test URL is missing.")
    url = url.strip()
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise ConfigError("The Odoo URL is not valid.")
    url = url.rstrip("/")
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        raise ConfigError("The Odoo URL is not valid.") from None
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    if scheme not in ("http", "https") or not host:
        raise ConfigError("The Odoo URL is not valid; it must look like https://host.")
    if parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ConfigError("The Odoo URL must be a plain base address with no credentials, path or query.")
    shown_host = f"[{host}]" if ":" in host else host
    canonical = f"{scheme}://{shown_host}" + (f":{port}" if port is not None else "")
    if environment == ENV_PRODUCTION:
        if scheme != "https":
            raise ConfigError("Production requires an https:// URL. Plain HTTP is allowed only for the test environment.")
        if _same_host_as_test_server(host):
            raise ConfigError("The production URL points at the test server. Production and test must not be mixed.")
    elif canonical != TEST_ODOO_URL:
        raise ConfigError("The test environment may only use the approved test server address.")
    return canonical


@dataclass(frozen=True)
class Settings:
    odoo_env: str | None = None
    odoo_url: str | None = None
    odoo_db: str | None = None
    odoo_username: str | None = None
    odoo_password: str | None = field(default=None, repr=False)  # API key or password; never printed
    odoo_timeout: float = 30.0

    @property
    def is_configured(self) -> bool:
        return all((self.odoo_env, self.odoo_url, self.odoo_db, self.odoo_username, self.odoo_password))

    def __repr__(self) -> str:
        return (f"Settings(odoo_env={self.odoo_env!r}, odoo_url={self.odoo_url!r}, odoo_db={self.odoo_db!r}, "
                f"odoo_username={self.odoo_username!r}, odoo_password={'***' if self.odoo_password else None}, "
                f"odoo_timeout={self.odoo_timeout})")

    __str__ = __repr__


def _any_odoo_variable(env) -> bool:
    return any(_clean(env.get(k)) for k in env if k.startswith(("ODOO_TEST_", "ODOO_PROD_")) or k in _LEGACY_VARS)


def load_settings(environ: dict[str, str] | None = None) -> Settings:
    env = os.environ if environ is None else environ

    raw_timeout = (env.get("ODOO_TIMEOUT") or "30").strip()
    try:
        timeout = float(raw_timeout)
        if not 1 <= timeout <= 300:
            raise ValueError
    except ValueError:
        raise ConfigError("ODOO_TIMEOUT must be a number of seconds between 1 and 300.") from None

    if any(_clean(env.get(k)) for k in _LEGACY_VARS):
        raise ConfigError("ODOO_URL, ODOO_DB, ODOO_USERNAME and ODOO_PASSWORD are no longer used. "
                          "Set ODOO_ENV and the ODOO_TEST_* or ODOO_PROD_* variables instead.")

    chosen = _clean(env.get("ODOO_ENV"))
    if chosen is None:
        if _any_odoo_variable(env):
            raise ConfigError("ODOO_ENV is not set. Set it to 'test' or 'production'; nothing is guessed.")
        return Settings(odoo_timeout=timeout)  # nothing configured: safe default, never connects
    if chosen not in ENVIRONMENTS:
        raise ConfigError("ODOO_ENV must be exactly 'test' or 'production'.")

    other = ENV_PRODUCTION if chosen == ENV_TEST else ENV_TEST
    for suffix in _CREDENTIAL_SUFFIXES:
        if _clean(env.get(_PREFIX[other] + suffix)):
            raise ConfigError(f"ODOO_ENV={chosen} but {_PREFIX[other]}* credentials are also set. "
                              "Remove the other environment's credentials so they cannot be mixed up.")

    prefix = _PREFIX[chosen]
    raw_url = _clean(env.get(prefix + "URL"))
    if chosen == ENV_TEST and raw_url is None:
        raw_url = TEST_ODOO_URL
    url = validate_url_for_environment(chosen, raw_url)
    return Settings(
        odoo_env=chosen,
        odoo_url=url,
        odoo_db=_clean(env.get(prefix + "DB")),
        odoo_username=_clean(env.get(prefix + "USERNAME")),
        odoo_password=_clean(env.get(prefix + "PASSWORD")),
        odoo_timeout=timeout,
    )
