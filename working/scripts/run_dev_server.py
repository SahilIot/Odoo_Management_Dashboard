
from __future__ import annotations
import contextlib
import os
import re
import shlex
import stat
import sys
from dataclasses import replace
from typing import Callable, Mapping, TextIO
from urllib.parse import parse_qsl, urlsplit

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

EXIT_OK, EXIT_CONFIG, EXIT_REFUSED, EXIT_DATABASE = 0, 2, 3, 4
PREFIX = "DASHBOARD_"
VAR_ENV, VAR_DEV_URL, VAR_PROD_URL = "DASHBOARD_ENV", "DASHBOARD_DEV_DATABASE_URL", "DASHBOARD_PROD_DATABASE_URL"
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
# libpq variables that could redirect the connection or supply a password. Only names are checked.
FORBIDDEN_PG_VARIABLES = ("PGPASSWORD", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGPASSFILE")
ALLOWED_URL_OPTIONS = ("sslmode", "connect_timeout", "application_name")
_OPTION_VALUE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
NO_DAILY_CHECK = "--no-daily-check"
DESKTOP_ADDRESS = "--desktop-address"
USAGE = f"usage: run_dev_server.py [--check-config | --check-odoo | {DESKTOP_ADDRESS} | {NO_DAILY_CHECK}]"
VAR_SECRET = "DASHBOARD_JWT_SECRET"
DATABASE_HELP = f"{VAR_DEV_URL} looks like postgresql+psycopg://USER@localhost/DATABASE. Its password belongs in ~/.pgpass."
SECRET_HELP = """DASHBOARD_JWT_SECRET signs the logins. Create it once; this command adds a random one to the settings file without showing it:
  printf '\\nDASHBOARD_JWT_SECRET=%s\\n' "$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')" >> {file}"""

class _Refused(Exception):
    pass

def _check_database_url(url: str) -> str:
   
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

def _start(settings, auto_sync=None) -> None:  # pragma: no cover - thin wrapper, replaced by a stub in tests
    from app.server import serve

    serve(settings, auto_sync)


def _auto_sync(env: Mapping[str, str], out: TextIO, test_backend: bool):
    from app.sync.autosync_settings import VAR_API_KEY, load

    settings = load(env, test_backend=test_backend)
    often = f"It runs every {_span(settings.interval_seconds)}, and only while somebody has the dashboard open."
    os.environ.pop(VAR_API_KEY, None)              # from here on only the settings object holds the key
    if settings.ready and settings.plain_http:
        print("Automatic Odoo sync: on (plain HTTP, TEST server only). WARNING: the API key and the data travel UNENCRYPTED. "
              + often, file=out)
    elif settings.ready:
        print("Automatic Odoo sync: on (HTTPS). " + often, file=out)
    elif settings.enabled:
        print(f"Automatic Odoo sync: OFF. {settings.problem}", file=out)
    else:
        print("Automatic Odoo sync: off (ODOO_AUTO_SYNC_ENABLED is not true).", file=out)
    return settings


def _span(seconds: int) -> str:
    return f"{seconds // 60} minute{'' if seconds == 60 else 's'}" if seconds % 60 == 0 else f"{seconds} seconds"


def _check_odoo(auto_sync, out: TextIO, err: TextIO, readers=None) -> int:
    if not auto_sync.ready:
        return EXIT_CONFIG
    from app.sync.provider import ProviderError
    from app.sync.scheduler import make_readers
    from app.sync.status import MESSAGES

    name = "HTTP" if auto_sync.plain_http else "HTTPS"
    try:
        (readers or make_readers)(auto_sync)[0].check_server()
    except ProviderError as exc:
        print(f"Odoo {name} check FAILED ({exc.code}). {MESSAGES.get(exc.code, 'The connection could not be made.')} The API key was not sent.", file=err)
        return EXIT_CONFIG
    print(f"Odoo {name} check passed: the server answered" + (". This connection is NOT encrypted." if auto_sync.plain_http else " and its certificate is valid.")
          + " The API key was not sent.", file=out)
    return EXIT_OK

def _settings_of(project: str | None, environ: Mapping[str, str] | None, err: TextIO) -> dict[str, str] | None:
    env = dict(os.environ if environ is None else environ)
    if project is None:
        return env
    from app.core import env_file

    try:
        env, notes = env_file.combine(env_file.read(project), env)
    except env_file.EnvFileError as exc:           # its text holds names and line numbers, never a value
        print(f"Configuration error: {exc}", file=err)
        return None
    for note in notes:
        print(note, file=err)
    return env


def _all_missing(project: str, env: Mapping[str, str], err: TextIO) -> bool:
    # Every required setting that is not there, at once and by name, with what to do about it.
    from app.core import env_file

    missing = [name for name in (VAR_SECRET, VAR_DEV_URL) if not str(env.get(name) or "").strip()]
    if missing:
        path = os.path.join(project, env_file.FILE_NAME)
        where = f"are missing in {path}" if os.path.exists(path) else f"are needed, and there is no settings file {path}"
        print(f"Configuration error: these settings {where}: {', '.join(missing)}.", file=err)
        if VAR_SECRET in missing:
            print(SECRET_HELP.format(file=shlex.quote(path)), file=err)
        if VAR_DEV_URL in missing:
            print(DATABASE_HELP, file=err)
    return bool(missing)


def _desktop_address(env: Mapping[str, str], out: TextIO, err: TextIO, who_answers=None) -> int:
    # Where the desktop application finds the backend. Only the port is looked at; no secret is needed or shown.
    from app.config import BIND_HOST, ConfigError
    from app.core import settings, startup

    try:
        port = settings._port(env)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=err)
        return EXIT_CONFIG
    if (who_answers or startup.who_answers)(port) != startup.OURS:
        print("The backend does not answer yet. Start it in another terminal with ./start_server.sh, then sign in.", file=err)
    print(f"http://{BIND_HOST}:{port}", file=out)
    return EXIT_OK


def _serve_once(project: str, settings, auto_sync, out: TextIO, err: TextIO) -> int:
    from app.core import startup

    with startup.only_one(project) as alone:
        found = startup.who_answers(settings.port)
        if found == startup.OURS or not alone:
            print("The backend is already running, so no second one was started. To restart it, press Ctrl+C in its own terminal first.", file=out)
            return EXIT_OK
        if found == startup.OTHER:
            print(f"Port {settings.port} is used by another program. Close it, or set another DASHBOARD_PORT.", file=err)
            return EXIT_CONFIG
        problem = startup.database_problem(settings)
        if problem is not None:
            print(problem, file=err)
            return EXIT_DATABASE
        startup.closing_the_terminal_stops_cleanly()
        print("The backend is starting. Press Ctrl+C to stop it.", file=out, flush=True)
        try:
            _start(settings, auto_sync)
        except KeyboardInterrupt:                  # the server has already finished its clean-up
            pass
        except SystemExit:
            print(f"The server could not start. Is port {settings.port} in use?", file=err)
            return EXIT_CONFIG
        print("The backend has stopped.", file=out)
        return EXIT_OK


def main(argv: list[str] | None = None, *, project: str | None = None, **options) -> int:
    # PROJECT is the folder of a real start: its settings file is read, its log is kept, and only one backend runs in it.
    asked = list(sys.argv[1:] if argv is None else argv)
    hide: list[str] = []
    log = contextlib.nullcontext()
    if project is not None and asked in ([], [NO_DAILY_CHECK]):
        from app.core.log import kept_log
        log = kept_log(project, hide)
    with log as path:
        if path is not None:
            print(f"Log file: {path}")
        return _main(asked, project=project, hide=hide, **options)


def _main(argv: list[str], *, project: str | None, hide: list[str], environ: Mapping[str, str] | None = None,
          runner: Callable[[object], None] | None = None, out: TextIO | None = None, err: TextIO | None = None,
          home: str | None = None, stat_fn: Callable[..., os.stat_result] = os.stat) -> int:
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    if argv not in ([], ["--check-config"], ["--check-odoo"], [DESKTOP_ADDRESS], [NO_DAILY_CHECK]):
        print(USAGE, file=err)  # arguments are never echoed
        return EXIT_CONFIG
    check_only = bool(argv) and argv != [NO_DAILY_CHECK]
    try:
        env = _settings_of(project, environ, err)
        if env is None:
            return EXIT_CONFIG
        hide.extend(v.strip() for v in (env.get(VAR_SECRET), env.get("ODOO_SYNC_API_KEY")) if isinstance(v, str) and len(v.strip()) >= 8)
        if argv == [DESKTOP_ADDRESS]:
            return _desktop_address(env, out, err)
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
        if project is not None and _all_missing(project, env, err):
            return EXIT_CONFIG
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
    except ModuleNotFoundError as exc:
        print(f"A Python package is missing ({exc.name}). Run: .venv/bin/python -m pip install -r requirements.txt", file=err)
        return EXIT_CONFIG
    except Exception as exc:  # fixed text only: details could hold secrets
        print(f"Unexpected error ({type(exc).__name__}); details withheld.", file=err)
        return EXIT_CONFIG

    test_backend = settings.environment == ENV_DEVELOPMENT
    warning = _pgpass_warning(home, stat_fn)
    if warning:
        print(warning, file=err)
    summary = (f"Dashboard (development) on http://{settings.bind_host}:{settings.port} - "
               f"database: configured (local, no password in the address, not contacted)")
    if check_only and argv != ["--check-odoo"]:
        print("Configuration OK. " + summary, file=out)
        _auto_sync(env, out, test_backend)
        return EXIT_OK
    if check_only:
        return _check_odoo(_auto_sync(env, out, test_backend), out, err)
    print(summary, file=out)
    auto_sync = _auto_sync(env, out, test_backend)
    if argv == [NO_DAILY_CHECK]:                   # kept in the memory of this process only
        auto_sync = replace(auto_sync, daily_check=False)
        print("Daily full check: OFF for this start only. No complete list is read automatically. The next start without this option checks again.", file=out)
    try:
        if project is not None and runner is None:
            return _serve_once(project, settings, auto_sync, out, err)
        runner(settings) if runner is not None else _start(settings, auto_sync)
    except Exception as exc:
        print(f"The server stopped with an error ({type(exc).__name__}); details withheld.", file=err)
        return EXIT_CONFIG
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main(project=_ROOT))
