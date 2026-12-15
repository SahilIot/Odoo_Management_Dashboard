"""Create the FIRST administrator account, once, by hand. It is never run automatically.

    python -B scripts/bootstrap_first_admin.py

Run it in the same terminal session and with the same DASHBOARD_* environment you use for the launcher
(see scripts/run_dev_server.py). The migration must already have been applied by you.

Safety properties:
  * The username, optional email and password are typed at prompts; the password is read with getpass
    (no echo) twice and is never accepted as an argument, an environment variable or a file.
  * Nothing is printed except fixed messages and the new username. The password and its hash are never shown.
  * It refuses to run if an ACTIVE administrator already exists, so it cannot be used to add a second account
    or to reset a password. Later accounts are created through the authenticated admin API.
    Recovery: the API never lets the last active administrator be demoted or deactivated, so zero active
    administrators can only come from direct database edits. In that case (only inactive administrators
    exist) this script may create a new administrator; the old accounts are not changed.
  * A PostgreSQL transaction-level advisory lock (app/auth/locks.py, the same one every administrator
    role/status change uses) is held from before the check until the insert is committed, so simultaneous
    runs cannot create more than one first administrator. If a second run waits longer than the database
    statement timeout it ends with a database error and creates nothing; run it again afterwards.
  * All configuration checks of the launcher apply (development only, local database, no password in the
    database address, no dangerous PG* variables). It connects to the local development PostgreSQL only
    when you run it, and only to read two table names and insert one user and one audit row.
  * There is no default account and no hardcoded password anywhere in the project.
"""
from __future__ import annotations

import getpass
import importlib.util
import io
import os
import sys
from datetime import datetime, timezone
from typing import Callable, Mapping, TextIO

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

EXIT_OK, EXIT_CONFIG, EXIT_REFUSED, EXIT_DATABASE = 0, 2, 3, 4


def _load_launcher():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "run_dev_server.py")
    spec = importlib.util.spec_from_file_location("run_dev_server_for_bootstrap", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(argv: list[str] | None = None, *, environ: Mapping[str, str] | None = None,
         input_fn: Callable[[str], str] = input, getpass_fn: Callable[[str], str] = getpass.getpass,
         engine_factory: Callable[[str], object] | None = None, out: TextIO | None = None,
         err: TextIO | None = None, clock: Callable[[], datetime] | None = None, home: str | None = None) -> int:
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    if list(sys.argv[1:] if argv is None else argv):
        print("usage: bootstrap_first_admin.py   (takes no arguments; everything is asked interactively)", file=err)
        return EXIT_CONFIG
    env = dict(os.environ if environ is None else environ)

    # 1. The launcher's own validation, unchanged: development only, local database, no password in the address.
    launcher = _load_launcher()
    check_out, check_err = io.StringIO(), io.StringIO()
    code = launcher.main(["--check-config"], environ=env, out=check_out, err=check_err, home=home)
    if check_err.getvalue():
        print(check_err.getvalue().rstrip("\n"), file=err)
    if code != 0:
        return code

    from app.auth import passwords, service
    from app.auth.locks import lock_administrators
    from app.core.settings import load_dashboard_settings
    from app.db.session import make_engine
    from sqlalchemy import inspect
    from sqlalchemy.orm import Session

    settings = load_dashboard_settings({k: v for k, v in env.items() if isinstance(k, str) and k.upper().startswith("DASHBOARD_")})

    # 2. Collect and validate the new account before touching the database.
    try:
        username = service.normalize_username(input_fn("Administrator username: "))
        email_raw = input_fn("Email (optional, press Enter to skip): ").strip()
        email = service.normalize_email(email_raw) if email_raw else None
        if username is None:
            print("The username must be 3-64 characters: letters, digits, '.', '_' or '-'.", file=err)
            return EXIT_CONFIG
        first = getpass_fn("Password (not shown): ")
        passwords.validate_password_policy(first, username)
        if getpass_fn("Repeat password: ") != first:
            print("The passwords did not match. Nothing was created.", file=err)
            return EXIT_CONFIG
    except (service.ValidationFailed, passwords.PasswordPolicyError) as exc:
        print(f"{exc} Nothing was created.", file=err)
        return EXIT_CONFIG

    # 3. Create the account (refuses if an administrator already exists).
    engine = (engine_factory or make_engine)(settings.require_database_url())
    try:
        if not all(inspect(engine).has_table(t) for t in ("users", "departments", "audit_logs")):
            print("The authentication tables were not found. Apply the migration first. Nothing was created.", file=err)
            return EXIT_DATABASE
        with Session(engine, expire_on_commit=False) as session:
            # One transaction-level advisory lock, taken BEFORE the check and released only by create_user's
            # COMMIT (or by a rollback), so two simultaneous runs cannot both see "no administrator".
            lock_administrators(session)
            if service.active_administrator_count(session) > 0:
                print("An active administrator already exists. This script only creates the first one.", file=err)
                return EXIT_REFUSED
            if service.administrator_count(session) > 0:
                print("Note: only inactive administrator accounts exist; creating a new administrator "
                      "(recovery). The old accounts are left unchanged.", file=err)
            now = (clock or (lambda: datetime.now(timezone.utc)))()
            service.create_user(session, None, username=username, email=email, password=first,
                                role="administrator", department=None, now=now, bootstrap=True)
        print(f"Administrator '{username}' created.", file=out)
        return EXIT_OK
    except (service.ValidationFailed, service.Conflict) as exc:
        print(f"{exc} Nothing was created.", file=err)
        return EXIT_CONFIG
    except Exception as exc:  # fixed text only: driver messages can contain host, role and database names
        print(f"The database step failed ({type(exc).__name__}); details withheld. Nothing was created.", file=err)
        return EXIT_DATABASE
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
