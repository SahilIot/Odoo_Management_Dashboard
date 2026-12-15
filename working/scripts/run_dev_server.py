"""Development-only launcher for the dashboard backend (loopback only).

Configuration comes ONLY from the process environment (``DASHBOARD_*`` names). This program reads no
file at all: no configuration files, and the contents of ``~/.pgpass`` are never read (only its
permission bits are looked at with ``os.stat``). Database authentication is left to PostgreSQL's own
password file, so the database URL must not contain a password.

It refuses production, any non-local database host, and a set of libpq environment variables that could
redirect the connection or carry a password. It never prints a database address, a password or a secret.
It does not connect to PostgreSQL or Odoo, and it changes no schema.

    python -B scripts/run_dev_server.py --check-config    # validate and print a safe summary only
    python -B scripts/run_dev_server.py                    # start on 127.0.0.1
"""
from __future__ import annotations

import os
import re
import stat
import sys
from typing import Callable, Mapping, TextIO
from urllib.parse import parse_qsl, urlsplit

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

EXIT_OK, EXIT_CONFIG, EXIT_REFUSED = 0, 2, 3
PREFIX = "DASHBOARD_"
VAR_ENV, VAR_DEV_URL, VAR_PROD_URL = "DASHBOARD_ENV", "DASHBOARD_DEV_DATABASE_URL", "DASHBOARD_PROD_DATABASE_URL"
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
# libpq variables that could redirect the connection or supply a password. Only names are checked.
FORBIDDEN_PG_VARIABLES = ("PGPASSWORD", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGPASSFILE")
ALLOWED_URL_OPTIONS = ("sslmode", "connect_timeout", "application_name")
_OPTION_VALUE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
USAGE = "usage: run_dev_server.py [--check-config]"


class _Refused(Exception):
    pass


def _check_database_url(url: str) -> str:
    """Returns the host class for the summary. Raises _Refused with fixed text; never echoes the URL."""
    if "#" in url:
        raise _Refused(f"{VAR_DEV_URL} must not contain '#' (it would be read differently by the database driver).")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # noqa: B018 - raises ValueError for a bad port
        options = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        raise _Refused(f"{VAR_DEV_URL} is not a valid address.") from None
    userinfo, at, _ = parts.netloc.rpartition("@")
    if not at or not userinfo:
        raise _Refused(f"{VAR_DEV_URL} must name the database user (postgresql+psycopg://USER@localhost/DB).")
    if ":" in userinfo:
        raise _Refused(f"{VAR_DEV_URL} must not contain a password. Put the password in ~/.pgpass instead.")
    if host is None or host.lower() not in LOCAL_HOSTS:
        raise _Refused(f"{VAR_DEV_URL} must use localhost, 127.0.0.1 or ::1 (development uses the local database only).")
    if any(name not in ALLOWED_URL_OPTIONS or not _OPTION_VALUE.fullmatch(value) for name, value in options):
        raise _Refused(f"{VAR_DEV_URL} contains an option that is not allowed here "
                       f"(allowed: {', '.join(ALLOWED_URL_OPTIONS)}).")
    _check_with_engine_parser(url)
    return "local"


def _check_with_engine_parser(url: str) -> None:
    """Re-check with the parser the database engine itself uses, so both readings must agree (fail closed)."""
    from sqlalchemy.engine import make_url

    try:
        parsed = make_url(url)
    except Exception:
        raise _Refused(f"{VAR_DEV_URL} is not a valid address.") from None
    if parsed.drivername != "postgresql+psycopg" or not parsed.username:
        raise _Refused(f"{VAR_DEV_URL} must be postgresql+psycopg://USER@localhost/DB.")
    if parsed.password is not None:
        raise _Refused(f"{VAR_DEV_URL} must not contain a password. Put the password in ~/.pgpass instead.")
    if parsed.host is None or parsed.host.lower() not in LOCAL_HOSTS:
        raise _Refused(f"{VAR_DEV_URL} must use localhost, 127.0.0.1 or ::1 (development uses the local database only).")
    for name, value in parsed.query.items():
        if name not in ALLOWED_URL_OPTIONS or not isinstance(value, str) or not _OPTION_VALUE.fullmatch(value):
            raise _Refused(f"{VAR_DEV_URL} contains an option or value that is not allowed here "
                           f"(allowed options: {', '.join(ALLOWED_URL_OPTIONS)}; simple values only).")


def _pgpass_warning(home: str | None, stat_fn: Callable[..., os.stat_result]) -> str | None:
    """Warn-only, permission bits only. The file's contents are never opened."""
    if os.name != "posix":
        return None
    path = os.path.join(home if home is not None else os.path.expanduser("~"), ".pgpass")
    try:
        info = stat_fn(path)
    except FileNotFoundError:
        return "WARNING: ~/.pgpass was not found, so PostgreSQL will have no password to use."
    except OSError:
        return "WARNING: ~/.pgpass could not be inspected."
    if not stat.S_ISREG(info.st_mode):
        return "WARNING: ~/.pgpass is not a regular file."
    if info.st_mode & 0o077:
        return "WARNING: ~/.pgpass is accessible to other users; PostgreSQL ignores it until you run: chmod 600 ~/.pgpass"
    return None


def _start(settings) -> None:  # pragma: no cover - thin wrapper, replaced by a stub in tests
    from app.server import serve

    serve(settings)


def main(argv: list[str] | None = None, *, environ: Mapping[str, str] | None = None,
         runner: Callable[[object], None] | None = None, out: TextIO | None = None, err: TextIO | None = None,
         home: str | None = None, stat_fn: Callable[..., os.stat_result] = os.stat) -> int:
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv not in ([], ["--check-config"]):
        print(USAGE, file=err)  # arguments are never echoed
        return EXIT_CONFIG
    check_only = bool(argv)
    env = dict(os.environ if environ is None else environ)
    try:
        for name in FORBIDDEN_PG_VARIABLES:
            if name in env:
                raise _Refused(f"{name} is set. It can redirect the database connection or carry a password; "
                               f"unset it and use ~/.pgpass.")
        dash = {k: v for k, v in env.items() if isinstance(k, str) and k.upper().startswith(PREFIX)}
        raw_env = dash.get(VAR_ENV)
        if isinstance(raw_env, str) and raw_env.strip().lower() == "production":
            raise _Refused("Production is refused: this launcher is for local development only.")
        raw_prod = dash.get(VAR_PROD_URL)
        if isinstance(raw_prod, str) and raw_prod.strip():
            raise _Refused(f"{VAR_PROD_URL} must not be set for the development launcher.")
        from app.config import ConfigError
        from app.core.settings import ENV_DEVELOPMENT, load_dashboard_settings
        try:
            settings = load_dashboard_settings(dash)
        except ConfigError as exc:
            print(f"Configuration error: {exc}", file=err)
            return EXIT_CONFIG
        if settings.environment != ENV_DEVELOPMENT:
            raise _Refused("Production is refused: this launcher is for local development only.")
        if settings.database_url is None:
            print(f"Configuration error: {VAR_DEV_URL} is required (no fallback database exists).", file=err)
            return EXIT_CONFIG
        _check_database_url(settings.database_url)
    except _Refused as exc:
        print(f"Refused: {exc}", file=err)
        return EXIT_REFUSED
    except Exception as exc:  # fixed text only: details could hold secrets
        print(f"Unexpected error ({type(exc).__name__}); details withheld.", file=err)
        return EXIT_CONFIG

    warning = _pgpass_warning(home, stat_fn)
    if warning:
        print(warning, file=err)
    summary = (f"Dashboard (development) on http://{settings.bind_host}:{settings.port} - "
               f"database: configured (local, no password in the address, not contacted)")
    if check_only:
        print("Configuration OK. " + summary, file=out)
        return EXIT_OK
    print(summary, file=out)
    try:
        (runner or _start)(settings)
    except Exception as exc:
        print(f"The server stopped with an error ({type(exc).__name__}); details withheld.", file=err)
        return EXIT_CONFIG
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
