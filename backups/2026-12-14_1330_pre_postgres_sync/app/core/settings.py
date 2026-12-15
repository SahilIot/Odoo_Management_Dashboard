"""Dashboard settings (Phase 1, step 1).

These are the dashboard backend's own settings. They are separate from the Odoo settings in
``app/config.py``, which stays the only place that knows about Odoo.

Rules this module enforces:

* Settings are built ONLY from a mapping that the caller passes in. This module never reads the
  process environment and never reads a .env file. Whoever starts the application decides what to
  pass (for example the process environment), so tests can pass any mapping they like.
* ``DASHBOARD_JWT_SECRET`` is required, must be at least 32 bytes (UTF-8) and must not be trivial.
  It has no default value. It never appears in repr, str, error messages or logs.
* The bind address defaults to 127.0.0.1 and must pass ``app.config.assert_loopback``.
* Unknown ``DASHBOARD_*`` names are refused (names only, never values), so a typo cannot silently
  fall back to a default.

Variables (all optional except the secret; a blank value counts as not set):

    DASHBOARD_JWT_SECRET    required, at least 32 bytes
    DASHBOARD_ENV           ``development`` (default) or ``production``
    DASHBOARD_BIND_HOST     default 127.0.0.1, loopback only
    DASHBOARD_PORT          default 8000, 1024 to 65535
    DASHBOARD_DATABASE_URL  ``sqlite:///...`` or ``postgresql+psycopg://...``; PostgreSQL only
                            in production. Never echoed back.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from app.config import BIND_HOST, DEFAULT_PORT, ConfigError, assert_loopback

__all__ = [
    "ConfigError",
    "DashboardSettings",
    "load_dashboard_settings",
    "MIN_JWT_SECRET_BYTES",
]

PREFIX = "DASHBOARD_"
VAR_ENV = "DASHBOARD_ENV"
VAR_JWT_SECRET = "DASHBOARD_JWT_SECRET"
VAR_BIND_HOST = "DASHBOARD_BIND_HOST"
VAR_PORT = "DASHBOARD_PORT"
VAR_DATABASE_URL = "DASHBOARD_DATABASE_URL"
KNOWN_VARIABLES = frozenset({VAR_ENV, VAR_JWT_SECRET, VAR_BIND_HOST, VAR_PORT, VAR_DATABASE_URL})

ENV_DEVELOPMENT = "development"
ENV_PRODUCTION = "production"
DASHBOARD_ENVIRONMENTS = (ENV_DEVELOPMENT, ENV_PRODUCTION)

MIN_JWT_SECRET_BYTES = 32
MIN_DISTINCT_SECRET_CHARS = 8
MIN_PORT, MAX_PORT = 1024, 65535
_MAX_URL_LENGTH = 2048
_SQLITE_PREFIX = "sqlite:///"
_POSTGRES_PREFIX = "postgresql+psycopg://"


@dataclass(frozen=True)
class DashboardSettings:
    environment: str
    jwt_secret: str = field(repr=False)
    bind_host: str
    port: int
    database_url: str | None = field(repr=False)

    @property
    def docs_enabled(self) -> bool:
        """Interactive API docs only in development."""
        return self.environment == ENV_DEVELOPMENT

    @property
    def database_kind(self) -> str | None:
        if self.database_url is None:
            return None
        return "sqlite" if self.database_url.startswith(_SQLITE_PREFIX) else "postgresql"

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
        if isinstance(key, str) and key.upper().startswith(PREFIX) and key not in KNOWN_VARIABLES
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


def _database_url(environ: Mapping[str, str], environment: str) -> str | None:
    value = _text(environ, VAR_DATABASE_URL)
    if value is None:
        return None
    if (len(value) > _MAX_URL_LENGTH or value != value.strip()
            or any(ch.isspace() or ord(ch) < 32 for ch in value)):
        raise ConfigError(f"{VAR_DATABASE_URL} is not a valid database address.")
    if not value.startswith((_SQLITE_PREFIX, _POSTGRES_PREFIX)):
        raise ConfigError(f"{VAR_DATABASE_URL} must start with {_SQLITE_PREFIX} or {_POSTGRES_PREFIX}.")
    if environment == ENV_PRODUCTION and not value.startswith(_POSTGRES_PREFIX):
        raise ConfigError(f"{VAR_DATABASE_URL} must be a PostgreSQL address ({_POSTGRES_PREFIX}...) "
                          f"when {VAR_ENV} is {ENV_PRODUCTION}.")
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
    )
