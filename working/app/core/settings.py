"""Dashboard settings.

These are the dashboard backend's own settings. They are separate from the Odoo settings in
``app/config.py``, which stays the only place that knows about Odoo.

Rules this module enforces:

* Settings are built ONLY from a mapping that the caller passes in. This module never reads the
  process environment and never reads a .env file. Whoever starts the application decides what to
  pass (for example the process environment), so tests can pass any mapping they like.
* ``DASHBOARD_JWT_SECRET`` is required, must be at least 32 bytes (UTF-8) and must not be trivial.
  It has no default value. It never appears in repr, str, error messages or logs.
* The bind address defaults to 127.0.0.1 and must pass ``app.config.assert_loopback``.
* The dashboard's primary database is PostgreSQL, always. There is no SQLite option here and no
  fallback to another database: if no PostgreSQL address is configured the value is simply ``None`` and
  code that needs the database must call ``require_database_url()``, which refuses.
* Each environment has its own database variable and only the selected one is used. The other
  environment's variable must not be present, so the two cannot be mixed up.
* A database on another machine must ask for an encrypted connection (``sslmode``).
* Unknown ``DASHBOARD_*`` names are refused (names only, never values), so a typo cannot silently
  fall back to a default.

Variables (all optional except the secret; a blank value counts as not set):

    DASHBOARD_JWT_SECRET        required, at least 32 bytes
    DASHBOARD_ENV               ``development`` (default) or ``production``
    DASHBOARD_BIND_HOST         default 127.0.0.1, loopback only
    DASHBOARD_PORT              default 8000, 1024 to 65535
    DASHBOARD_DEV_DATABASE_URL  used when DASHBOARD_ENV is development; ``postgresql+psycopg://...``
    DASHBOARD_PROD_DATABASE_URL used when DASHBOARD_ENV is production;  ``postgresql+psycopg://...``
    DASHBOARD_LOG_LEVEL         optional; DEBUG, INFO, WARNING or ERROR. Default INFO in development and
                                WARNING in production. DEBUG is refused in production.
    DASHBOARD_LOG_FILE          optional; absolute path of a log file (rotated at 5 MB, 5 files, mode 0600).
                                Without it, safe log lines go to standard error. An unusable path never
                                stops the application starting.
    DASHBOARD_ODOO_WEB_URL      optional; the Odoo WEB address used only to build "Open in Odoo" links
                                (scheme, host and optional port; no path, no credentials). It is separate
                                from the XML-RPC settings, is never used to connect, and production
                                requires https.

Database addresses contain a password. They are never echoed back and never printed.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

from app.config import BIND_HOST, DEFAULT_PORT, ConfigError, assert_loopback

__all__ = [
    "ConfigError",
    "DashboardSettings",
    "load_dashboard_settings",
    "MIN_JWT_SECRET_BYTES",
    "validate_web_link_base",
]

PREFIX = "DASHBOARD_"
VAR_ENV = "DASHBOARD_ENV"
VAR_JWT_SECRET = "DASHBOARD_JWT_SECRET"
VAR_BIND_HOST = "DASHBOARD_BIND_HOST"
VAR_PORT = "DASHBOARD_PORT"
VAR_DEV_DATABASE_URL = "DASHBOARD_DEV_DATABASE_URL"
VAR_PROD_DATABASE_URL = "DASHBOARD_PROD_DATABASE_URL"
VAR_ODOO_WEB_URL = "DASHBOARD_ODOO_WEB_URL"
KNOWN_VARIABLES = frozenset({VAR_ENV, VAR_JWT_SECRET, VAR_BIND_HOST, VAR_PORT,
                             VAR_DEV_DATABASE_URL, VAR_PROD_DATABASE_URL})
VAR_LOG_LEVEL = "DASHBOARD_LOG_LEVEL"
VAR_LOG_FILE = "DASHBOARD_LOG_FILE"
OPTIONAL_VARIABLES = frozenset({VAR_ODOO_WEB_URL, VAR_LOG_LEVEL, VAR_LOG_FILE})      # accepted, but not part of the sample configuration template

ENV_DEVELOPMENT = "development"
ENV_PRODUCTION = "production"
DASHBOARD_ENVIRONMENTS = (ENV_DEVELOPMENT, ENV_PRODUCTION)
_DATABASE_VARIABLE = {ENV_DEVELOPMENT: VAR_DEV_DATABASE_URL, ENV_PRODUCTION: VAR_PROD_DATABASE_URL}

MIN_JWT_SECRET_BYTES = 32
MIN_DISTINCT_SECRET_CHARS = 8
MIN_PORT, MAX_PORT = 1024, 65535
_MAX_URL_LENGTH = 2048
POSTGRES_SCHEME = "postgresql+psycopg"
_POSTGRES_PREFIX = POSTGRES_SCHEME + "://"
_LOCAL_DATABASE_HOSTS = ("127.0.0.1", "localhost", "::1")
_ENCRYPTED_SSLMODES = ("require", "verify-ca", "verify-full")


@dataclass(frozen=True)
class DashboardSettings:
    environment: str
    jwt_secret: str = field(repr=False)
    bind_host: str
    port: int
    database_url: str | None = field(repr=False)
    web_link_base: str | None = None
    log_level: str = "INFO"
    log_file: str | None = field(default=None, repr=False)

    @property
    def docs_enabled(self) -> bool:
        """Interactive API docs only in development."""
        return self.environment == ENV_DEVELOPMENT

    @property
    def database_kind(self) -> str | None:
        return "postgresql" if self.database_url else None

    def require_database_url(self) -> str:
        """The PostgreSQL address for the selected environment, or a refusal. There is no fallback."""
        if not self.database_url:
            raise ConfigError(f"{_DATABASE_VARIABLE[self.environment]} is not set. The dashboard has no "
                              f"fallback database; configure a PostgreSQL address.")
        return self.database_url

    def __repr__(self) -> str:
        return (
            f"DashboardSettings(environment={self.environment!r}, bind_host={self.bind_host!r}, "
            f"port={self.port}, database={self.database_kind or 'not set'}, jwt_secret=<hidden>)"
        )

    __str__ = __repr__


def _text(environ: Mapping[str, str], name: str) -> str | None:
    """Return the value as text, or None when it is missing or blank. Never echoes the value."""
    if name not in environ:
        return None
    raw = environ[name]
    if not isinstance(raw, str):
        raise ConfigError(f"{name} must be text.")
    return raw if raw.strip() else None


def _check_names(environ: Mapping[str, str]) -> None:
    unknown = sorted(
        key for key in environ
        if isinstance(key, str) and key.upper().startswith(PREFIX) and key not in KNOWN_VARIABLES | OPTIONAL_VARIABLES
    )
    if unknown:
        raise ConfigError("Unknown dashboard setting name(s): " + ", ".join(unknown)
                          + ". Check the spelling; names are case-sensitive.")


def _jwt_secret(environ: Mapping[str, str]) -> str:
    secret = _text(environ, VAR_JWT_SECRET)
    if secret is None:
        raise ConfigError(f"{VAR_JWT_SECRET} is required. It has no default; set a random value of "
                          f"at least {MIN_JWT_SECRET_BYTES} bytes.")
    if secret != secret.strip():
        raise ConfigError(f"{VAR_JWT_SECRET} must not start or end with whitespace.")
    try:
        size = len(secret.encode("utf-8"))
    except UnicodeEncodeError:
        raise ConfigError(f"{VAR_JWT_SECRET} must be valid text.") from None
    if size < MIN_JWT_SECRET_BYTES:
        raise ConfigError(f"{VAR_JWT_SECRET} is too short: at least {MIN_JWT_SECRET_BYTES} bytes are "
                          f"required.")
    if len(set(secret)) < MIN_DISTINCT_SECRET_CHARS:
        raise ConfigError(f"{VAR_JWT_SECRET} is too repetitive; use a random value.")
    return secret


def _environment(environ: Mapping[str, str]) -> str:
    value = _text(environ, VAR_ENV)
    if value is None:
        return ENV_DEVELOPMENT
    if value not in DASHBOARD_ENVIRONMENTS:
        raise ConfigError(f"{VAR_ENV} must be exactly one of: {', '.join(DASHBOARD_ENVIRONMENTS)}.")
    return value


def _bind_host(environ: Mapping[str, str]) -> str:
    value = _text(environ, VAR_BIND_HOST)
    if value is None:
        return BIND_HOST
    try:
        return assert_loopback(value)
    except ConfigError:
        raise ConfigError(f"{VAR_BIND_HOST} must be {BIND_HOST}: the backend may not listen on the "
                          f"office network during development.") from None


def _port(environ: Mapping[str, str]) -> int:
    value = _text(environ, VAR_PORT)
    if value is None:
        return DEFAULT_PORT
    if not (value.isascii() and value.isdigit()):
        raise ConfigError(f"{VAR_PORT} must be a whole number made of digits 0-9 only.")
    port = int(value)
    if not MIN_PORT <= port <= MAX_PORT:
        raise ConfigError(f"{VAR_PORT} must be between {MIN_PORT} and {MAX_PORT}.")
    return port


def _check_postgres_url(name: str, value: str) -> None:
    """Shape checks only. Nothing here connects, resolves a name or echoes the value."""
    # '#' is refused outright: Python's URL parser treats it as the start of a fragment and ignores the rest,
    # while SQLAlchemy/libpq read the same text as part of the address (host/option smuggling).
    if (len(value) > _MAX_URL_LENGTH or value != value.strip() or "#" in value
            or any(ch.isspace() or ord(ch) < 32 for ch in value)):
        raise ConfigError(f"{name} is not a valid database address.")
    if not value.startswith(_POSTGRES_PREFIX):
        raise ConfigError(f"{name} must start with {_POSTGRES_PREFIX} (PostgreSQL only; there is no "
                          f"other supported database).")
    try:
        parts = urlsplit(value)
        host = parts.hostname
        database = parts.path.lstrip("/")
        parts.port  # noqa: B018 - raises ValueError for an invalid port
        query = parse_qs(parts.query)
    except ValueError:
        raise ConfigError(f"{name} is not a valid database address.") from None
    if not host or not database or "/" in database:
        raise ConfigError(f"{name} must name a host and a database.")
    if host.lower() not in _LOCAL_DATABASE_HOSTS:
        sslmode = (query.get("sslmode") or [""])[-1]
        if sslmode not in _ENCRYPTED_SSLMODES:
            raise ConfigError(f"{name} points to another machine, so it must contain sslmode="
                              f"{' or '.join(_ENCRYPTED_SSLMODES)} (an encrypted connection).")


def _database_url(environ: Mapping[str, str], environment: str) -> str | None:
    selected = _DATABASE_VARIABLE[environment]
    other = _DATABASE_VARIABLE[ENV_PRODUCTION if environment == ENV_DEVELOPMENT else ENV_DEVELOPMENT]
    if _text(environ, other) is not None:
        raise ConfigError(f"{other} must not be set while {VAR_ENV} is {environment}. The development "
                          f"and production databases are never mixed.")
    value = _text(environ, selected)
    if value is None:
        return None
    _check_postgres_url(selected, value)
    return value


def validate_web_link_base(value: object, *, require_https: bool = False) -> str:
    """The normalised Odoo web base address (``scheme://host[:port]``, no trailing slash) or ConfigError.

    Shape checks only: nothing connects or resolves a name. The value is used solely as the prefix of
    "Open in Odoo" links, so a path, query, fragment or credentials are refused.
    """
    bad = ConfigError(f"{VAR_ODOO_WEB_URL} must be http(s)://host[:port] with no path, query, fragment or credentials.")
    if (not isinstance(value, str) or not value or len(value) > 200 or value != value.strip()
            or any(ch.isspace() or ord(ch) < 32 or ord(ch) > 126 for ch in value) or any(ch in value for ch in "#?;\\@%")):
        raise bad
    try:
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise bad from None
    if parts.scheme not in ("http", "https") or not host or parts.path not in ("", "/") or parts.query or parts.fragment:
        raise bad
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise bad
    if port is not None and not 1 <= port <= 65535:
        raise bad
    if require_https and parts.scheme != "https":
        raise ConfigError(f"{VAR_ODOO_WEB_URL} must use https in production.")
    shown = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{shown}" + (f":{port}" if port is not None else "")


def _web_link_base(environ: Mapping[str, str], environment: str) -> str | None:
    value = _text(environ, VAR_ODOO_WEB_URL)
    if value is None:
        return None
    return validate_web_link_base(value, require_https=environment == ENV_PRODUCTION)


LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
MAX_LOG_FILE_LENGTH = 512


def _log_level(environ: Mapping[str, str], environment: str) -> str:
    value = _text(environ, VAR_LOG_LEVEL)
    if value is None:
        return "INFO" if environment == ENV_DEVELOPMENT else "WARNING"
    level = value.strip().upper()
    if level not in LOG_LEVELS:
        raise ConfigError(f"{VAR_LOG_LEVEL} must be one of: {', '.join(LOG_LEVELS)}.")
    if level == "DEBUG" and environment == ENV_PRODUCTION:
        raise ConfigError(f"{VAR_LOG_LEVEL}=DEBUG is not allowed in production.")
    return level


def _log_file(environ: Mapping[str, str]) -> str | None:
    """Text checks only (the file system is looked at when logging starts). The value is never echoed."""
    value = _text(environ, VAR_LOG_FILE)
    if value is None:
        return None
    if (value != value.strip() or len(value) > MAX_LOG_FILE_LENGTH or not value.startswith("/") or value.endswith("/")
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in value) or ".." in value.split("/")):
        raise ConfigError(f"{VAR_LOG_FILE} must be an absolute file path without '..' or control characters.")
    return value


def load_dashboard_settings(environ: Mapping[str, str]) -> DashboardSettings:
    """Build the settings from ``environ``. The mapping is required and is never modified.

    Nothing else is consulted: not the process environment, not a .env file.
    """
    if not isinstance(environ, Mapping):
        raise TypeError("load_dashboard_settings() needs an explicit mapping of names to text values.")
    _check_names(environ)
    environment = _environment(environ)
    return DashboardSettings(
        environment=environment,
        jwt_secret=_jwt_secret(environ),
        bind_host=_bind_host(environ),
        port=_port(environ),
        database_url=_database_url(environ, environment),
        web_link_base=_web_link_base(environ, environment),
        log_level=_log_level(environ, environment),
        log_file=_log_file(environ),
    )
