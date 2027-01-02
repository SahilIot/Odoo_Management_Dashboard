# Run once after the dashboard was pointed at another Odoo TEST database: saves a backup of the dashboard's own database, then empties only the
# tables that hold data read from Odoo. Users, passwords, sessions and the audit log stay. Odoo is never contacted.
from __future__ import annotations
import os
import subprocess
import sys
from datetime import datetime
from typing import Callable, Mapping, TextIO

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

EXIT_OK, EXIT_CONFIG, EXIT_REFUSED, EXIT_DATABASE = 0, 2, 3, 4
# children first: odoo_records points at sync_runs
ODOO_TABLES = ("odoo_records", "picking_ready_tracking", "alert_stage_tracking", "sync_state", "sync_leases", "odoo_field_catalog", "sync_runs")
OPTIONAL_TABLES = ("task_stage_tracking",)      # also holds data from Odoo; it exists once migration 0009 has run
KEPT_TABLES = ("users", "departments", "audit_logs")
BACKUP_FOLDER = ".backups"
CLEAR_TIMEOUT_MS = 600_000


def save_backup(url: str, path: str, run: Callable = subprocess.run) -> str | None:
    # Why the backup could not be made, or None. The password comes from ~/.pgpass, as for the backend.
    from sqlalchemy.engine import make_url

    u = make_url(url)
    old = os.umask(0o077)
    try:
        made = run(["pg_dump", "--format=custom", "--no-password", f"--file={path}", f"--host={u.host}", f"--port={u.port or 5432}", f"--username={u.username}",
                    f"--dbname={u.database}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if made.returncode != 0:
            return f"pg_dump ended with code {made.returncode}."
        listed = run(["pg_restore", "--list", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    except FileNotFoundError:
        return "The program pg_dump was not found. It belongs to PostgreSQL (package postgresql-client)."
    finally:
        os.umask(old)
    found = listed.stdout or ""
    wanted = ODOO_TABLES + KEPT_TABLES + tuple(t for t in OPTIONAL_TABLES if f"TABLE public {t} " in found)
    missing = [t for t in wanted if f"TABLE DATA public {t} " not in found]
    return "The backup is not complete." if listed.returncode != 0 or missing else None


def clear(engine) -> tuple[dict[str, int], dict[str, int]]:
    # Everything or nothing: one transaction.
    from sqlalchemy import func, inspect, select

    from app.db.base import Base

    tables = Base.metadata.tables
    count = lambda c, name: c.execute(select(func.count()).select_from(tables[name])).scalar_one()
    with engine.begin() as c:
        if engine.dialect.name == "postgresql":
            c.exec_driver_sql(f"SET LOCAL statement_timeout = {CLEAR_TIMEOUT_MS}")
        kept = {name: count(c, name) for name in KEPT_TABLES}
        emptied = ODOO_TABLES + tuple(t for t in OPTIONAL_TABLES if inspect(c).has_table(t))
        gone = {name: c.execute(tables[name].delete()).rowcount for name in emptied}
        if {name: count(c, name) for name in KEPT_TABLES} != kept or any(count(c, name) for name in emptied):
            raise RuntimeError("unexpected counts")
    return gone, kept


def main(argv: list[str] | None = None, *, project: str = _ROOT, environ: Mapping[str, str] | None = None, ask: Callable[[str], str] = input,
         out: TextIO | None = None, err: TextIO | None = None, engine_factory: Callable | None = None, backup: Callable = save_backup) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    if list(sys.argv[1:] if argv is None else argv):
        print("usage: switch_odoo_database.py", file=err)
        return EXIT_CONFIG
    try:
        from sqlalchemy.exc import SQLAlchemyError
        from sqlalchemy.orm import Session

        from app.config import ConfigError
        from app.core import env_file, startup
        from app.core.settings import ENV_DEVELOPMENT, load_dashboard_settings
        from app.db.session import make_engine
        from app.sync import status
        from app.sync.autosync_settings import TEST_DATABASE, VAR_DATABASE

        try:
            env, _ = env_file.combine(env_file.read(project), os.environ if environ is None else environ)
            settings = load_dashboard_settings({k: v for k, v in env.items() if k.upper().startswith("DASHBOARD_")})
            if settings.environment != ENV_DEVELOPMENT:
                print("Refused: this is only for the development dashboard.", file=err)
                return EXIT_REFUSED
            url = settings.require_database_url()
        except (ConfigError, env_file.EnvFileError) as exc:
            print(f"Configuration error: {exc}", file=err)
            return EXIT_CONFIG
        if (env.get(VAR_DATABASE) or "").strip() != TEST_DATABASE:
            print(f"Stopped: {VAR_DATABASE} in the settings must be {TEST_DATABASE} first. Nothing was changed.", file=err)
            return EXIT_CONFIG
        with startup.only_one(project) as alone:
            if not alone or startup.who_answers(settings.port) is not None:
                print("Stopped: the backend is running. Press Ctrl+C in its terminal first. Nothing was changed.", file=err)
                return EXIT_REFUSED
            problem = startup.database_problem(settings, engine_factory)
            if problem is not None:
                print(problem, file=err)
                return EXIT_DATABASE
            engine = (engine_factory or make_engine)(url)
            try:
                with Session(engine) as s:
                    needed = status.of_other_database(s)
                if not needed:
                    print(f"Nothing to do: no data of another Odoo database is stored. The dashboard reads {TEST_DATABASE}.", file=out)
                    return EXIT_OK
                print(f"The dashboard will read {TEST_DATABASE} from now on.\n"
                      "The data stored from the earlier Odoo database is saved to a backup file and then removed from the dashboard.\n"
                      "Users, passwords and the audit log stay. Odoo is not contacted.", file=out)
                if ask("Type SWITCH to go on: ").strip() != "SWITCH":
                    print("Stopped. Nothing was changed.", file=out)
                    return EXIT_REFUSED
                folder = os.path.join(project, BACKUP_FOLDER)
                os.makedirs(folder, mode=0o700, exist_ok=True)
                path = os.path.join(folder, f"before_{TEST_DATABASE}_{datetime.now():%Y%m%d_%H%M%S}.dump")
                print("Saving the backup...", file=out, flush=True)
                problem = backup(url, path)
                if problem is not None:
                    print(f"Stopped: the backup could not be made. {problem} Nothing was changed.", file=err)
                    return EXIT_DATABASE
                print(f"Backup saved: {path}", file=out)
                gone, kept = clear(engine)
            finally:
                engine.dispose()
        print(f"Removed from the dashboard: {gone['odoo_records']:,} records and {gone['sync_runs']:,} sync entries of the earlier database.", file=out)
        print(f"Kept: {kept['users']} user(s) and {kept['audit_logs']:,} audit entries.", file=out)
        print("Done. Start the backend with ./start_server.sh and open the dashboard: the first sync reads everything once.", file=out)
        return EXIT_OK
    except (EOFError, KeyboardInterrupt):
        print("\nStopped. Nothing was changed.", file=err)
        return EXIT_REFUSED
    except SQLAlchemyError as exc:
        print(f"The database refused the change ({type(exc).__name__}). Nothing was changed.", file=err)
        return EXIT_DATABASE
    except Exception as exc:                    # fixed text only
        print(f"Unexpected error ({type(exc).__name__}). Details withheld.", file=err)
        return EXIT_DATABASE


if __name__ == "__main__":
    sys.exit(main())
