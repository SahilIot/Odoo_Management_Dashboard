"""MANUAL, TEST-ONLY synchronisation of Odoo ``purchase.order`` into the local dashboard database.

Dry run by default: with no options it prints the plan and does nothing (no prompt, no network, no database).
``--execute`` performs ONE full synchronisation, interactively:

  1. reads the DASHBOARD_* settings from the process environment (names below; the script never reads a .env file),
     checks that the local PostgreSQL database is reachable and has the sync tables, BEFORE asking for anything;
  2. asks you to type the database name (must be exactly ``newera_staging``) and the numeric user id;
  3. asks for ``YES`` and for ``I ACCEPT PLAIN HTTP FOR TEST`` (the connection is NOT encrypted);
  4. sends the keyless ``common.version()`` request, and only then asks for the API key, typed with hidden input;
  5. runs the existing SyncService through the existing read-only provider, with ``odoo_test_http_read``.

Odoo side (TEST only, pinned to http://192.168.1.4:8080): model ``purchase.order`` only; ``fields_get`` once (to check the
ten approved fields against the real field types) and ``search_read`` in pages of ``--page-size`` rows (default 100,
keyset paging by id, no offset) with exactly the ten approved fields. Nothing is created, changed or deleted in Odoo.
Local side: upserts into ``odoo_records`` keyed by (TEST, purchase.order, Odoo id), so running it again is safe, and
records ``sync_runs`` / ``sync_state`` / ``odoo_field_catalog`` rows. Records deleted in Odoo are NOT removed here.

Environment variable NAMES used (values are never printed): DASHBOARD_JWT_SECRET (required by the settings loader),
DASHBOARD_DEV_DATABASE_URL (local PostgreSQL, no password in it; the password comes from ~/.pgpass), and optionally
DASHBOARD_ODOO_WEB_URL (only to show the link check). The API key is never read from the environment or a file.

The summary prints counts only: no record names, suppliers or amounts, and no credentials.
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
import warnings
from collections.abc import Mapping
from typing import Callable

_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(_HERE), _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from sqlalchemy import select, text  # noqa: E402

from app.auth.roles import Role  # noqa: E402
from app.auth.scope import DepartmentScope  # noqa: E402
from app.config import ConfigError  # noqa: E402
from app.core.settings import ENV_DEVELOPMENT, load_dashboard_settings  # noqa: E402
from app.db.session import make_engine, make_session_factory  # noqa: E402
from app.models.sync import OdooRecord, SyncRun  # noqa: E402
from app.purchases import service as purchases  # noqa: E402
from app.purchases.links import build_purchase_url  # noqa: E402
from app.sync.approved_fields import APPROVED_FIELDS  # noqa: E402
from app.sync.odoo_provider import OdooReadOnlyProvider  # noqa: E402
from app.sync.provider import ProviderError  # noqa: E402
from app.sync.service import SyncRefused, SyncService  # noqa: E402
from odoo_test_http import PINNED_BASE_URL, fetch_version  # noqa: E402
from odoo_test_http_read import MODEL, OdooTestHttpPurchaseReader  # noqa: E402
from run_dev_server import _check_database_url, _Refused  # noqa: E402
from verify_purchase_metadata_http import ACK_PHRASE, HTTP_RISK_NOTE, MAX_UID_ATTEMPTS, parse_uid  # noqa: E402

EXIT_OK, EXIT_FATAL, EXIT_USAGE = 0, 1, 2
EXPECTED_DATABASE = "newera_staging"
DEFAULT_PAGE_SIZE, MAX_SCRIPT_PAGE_SIZE = 100, 200
MAX_PAGES, MAX_RECORDS = 500, 50_000
FIELDS = tuple(APPROVED_FIELDS[MODEL])


def plan_lines(page_size: int) -> list[str]:
    return [
        f"Destination : {PINNED_BASE_URL}  (Odoo TEST only, plain HTTP, pinned in code)",
        f"Database    : {EXPECTED_DATABASE}  (you must type it)",
        f"Model       : {MODEL} only, every state, read-only",
        f"Fields      : {', '.join(FIELDS)}",
        "Requests    : 1 keyless version(); 1 fields_get (metadata check); then search_read pages of "
        f"{page_size} rows (limit {page_size + 1} with one look-ahead row), keyset paging by id, until the end",
        "Odoo writes : none. No create, write or unlink; no other model; no chatter, activities, attachments or employees",
        "Local writes: odoo_records (upsert by Odoo id), sync_runs, sync_state, odoo_field_catalog in the local PostgreSQL",
        f"Limits      : at most {MAX_PAGES} pages and {MAX_RECORDS} records; hitting a limit is reported as PARTIAL, not success",
        "Environment : DASHBOARD_JWT_SECRET and DASHBOARD_DEV_DATABASE_URL must be set (names only; values never shown)",
    ]


class _CountingProvider:
    """Wraps the read-only provider to count batches and rows fetched. It adds no capability."""
    source_environment = "TEST"

    def __init__(self, inner):
        self._inner, self.batches, self.fetched = inner, 0, 0

    def discover_fields(self, model):
        return self._inner.discover_fields(model)

    def fetch_page(self, *args, **kwargs):
        page = self._inner.fetch_page(*args, **kwargs)
        self.batches += 1
        self.fetched += len(page.records)
        return page


def _ask(prompt: str, input_fn: Callable[[str], str]) -> str:
    return input_fn(prompt).strip()


def check_database(engine) -> str | None:
    """None when the local database answers and has the sync tables; otherwise a fixed message (never the address)."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1")).scalar_one()
            conn.execute(text("SELECT count(*) FROM sync_runs")).scalar_one()
            conn.execute(text("SELECT count(*) FROM odoo_records")).scalar_one()
    except Exception:
        return ("The local dashboard database could not be reached, or its sync tables are missing "
                "(the migrations may not have been applied). Nothing was sent to Odoo.")
    return None


def load_config(environ: Mapping[str, str]):
    dash = {k: v for k, v in environ.items() if isinstance(k, str) and k.upper().startswith("DASHBOARD_")}
    settings = load_dashboard_settings(dash)
    if settings.environment != ENV_DEVELOPMENT:
        raise _Refused("Only the development environment is supported by this TEST synchronisation.")
    _check_database_url(settings.require_database_url())
    return settings


def summarise_local(sf, web_base: str | None, run_id: int, out) -> dict:
    scope = DepartmentScope.for_user(Role.ADMINISTRATOR, None)
    with sf() as s:
        orders = purchases.load_orders(s, scope)
        stored = len(list(s.scalars(select(OdooRecord.odoo_id).where(OdooRecord.source_environment == "TEST",
                                                                       OdooRecord.model == MODEL))))
        run = s.get(SyncRun, run_id)
        started, finished = (run.started_at, run.finished_at) if run else (None, None)
    kpi = purchases.summarize(orders)
    links = [o.id for o in orders if build_purchase_url(web_base, o.id)]
    lines = [f"Stored purchase orders now in the local database : {stored}",
             f"Run started / finished (UTC)                      : {started} / {finished}",
             "Counts by approved state group (no names or amounts): "
             f"draft {kpi['draft']}, pending approval {kpi['pending_approval']}, confirmed {kpi['confirmed']}, "
             f"cancelled {kpi['cancelled']}, other {kpi['other']}, open {kpi['open']}, unassigned {kpi['unassigned']}",
             f"Open-in-Odoo links that can be generated           : {len(links)} of {len(orders)}"
             + ("" if web_base else "  (DASHBOARD_ODOO_WEB_URL is not set in this terminal, so none; the backend needs it)")]
    if links:
        lines.append(f"Link format check (lowest id, nothing is opened)     : {build_purchase_url(web_base, min(links))}")
    for line in lines:
        print(line, file=out)
    return {"stored": stored, "links": len(links), "orders": len(orders)}


def main(argv=None, **kwargs) -> int:
    err = kwargs.get("err") or sys.stderr
    try:
        return _run(argv, **kwargs)
    except (EOFError, KeyboardInterrupt):
        print("\nInput ended or the run was interrupted. Stopped.", file=err)
        return EXIT_FATAL


def _run(argv=None, *, input_fn=input, getpass_fn=getpass.getpass, transport_factory=OdooTestHttpPurchaseReader,
         version_fn=fetch_version, engine_factory=make_engine, environ=None, out=None, err=None, require_tty=True) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    parser = argparse.ArgumentParser(description="Manual TEST-only Purchase Order synchronisation (dry run by default).")
    parser.add_argument("--execute", action="store_true", help="really contact the Odoo TEST server (default: dry run)")
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE, help=f"rows per request, 1-{MAX_SCRIPT_PAGE_SIZE}")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return EXIT_USAGE
    if not 1 <= args.page_size <= MAX_SCRIPT_PAGE_SIZE:
        print(f"--page-size must be between 1 and {MAX_SCRIPT_PAGE_SIZE}.", file=err)
        return EXIT_USAGE
    if not args.execute:
        for line in plan_lines(args.page_size):
            print(line, file=out)
        print("\n" + HTTP_RISK_NOTE, file=out)
        print("\nDry run: no prompts were shown and nothing was sent or stored.", file=out)
        return EXIT_OK
    if require_tty and not sys.stdin.isatty():
        print("Run this in an interactive terminal so the API key can be typed with hidden input.", file=err)
        return EXIT_FATAL

    try:
        settings = load_config(os.environ if environ is None else environ)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=err)
        return EXIT_USAGE
    except _Refused as exc:
        print(f"Refused: {exc}", file=err)
        return EXIT_USAGE
    except Exception as exc:  # fixed text: details could hold secrets
        print(f"Unexpected configuration error ({type(exc).__name__}); details withheld.", file=err)
        return EXIT_USAGE
    try:
        engine = engine_factory(settings.require_database_url())
    except Exception as exc:
        print(f"The local database engine could not be created ({type(exc).__name__}); details withheld.", file=err)
        return EXIT_FATAL
    try:
        problem = check_database(engine)
        if problem:
            print(problem, file=err)
            return EXIT_FATAL
        return _interactive(args, settings, engine, input_fn, getpass_fn, transport_factory, version_fn, out, err)
    finally:
        engine.dispose()


def _interactive(args, settings, engine, input_fn, getpass_fn, transport_factory, version_fn, out, err) -> int:
    print("Local database check passed. Nothing has been sent to Odoo yet.", file=out)
    db = _ask("Odoo TEST database name: ", input_fn)
    if db != EXPECTED_DATABASE:
        print(f"The database name must be exactly {EXPECTED_DATABASE}. Stopped: nothing was sent.", file=err)
        return EXIT_FATAL
    uid = None
    for attempt in range(1, MAX_UID_ATTEMPTS + 1):
        uid, problem = parse_uid(input_fn("Odoo user id of the dedicated read-only account (a number): "))
        if problem is None:
            break
        print(problem, file=err)
    else:
        print("Too many invalid user ids. Stopped: no API key was requested and nothing was sent.", file=err)
        return EXIT_FATAL

    print("\n=== Plan (nothing has been sent yet) ===", file=out)
    for line in plan_lines(args.page_size):
        print(line, file=out)
    print("\n" + HTTP_RISK_NOTE, file=out)
    if _ask("\nType YES to continue, anything else cancels: ", input_fn) != "YES":
        print("Cancelled. Nothing was sent.", file=out)
        return EXIT_FATAL
    if _ask(f"To accept the plain-HTTP risk for the TEST server, type exactly: {ACK_PHRASE}\n> ", input_fn) != ACK_PHRASE:
        print("The risk acknowledgment did not match. Stopped: no API key was requested and nothing was sent.", file=out)
        return EXIT_FATAL

    print("\nChecking the server (keyless version request) ...", file=out)
    try:
        version_fn()
    except ProviderError as exc:
        print(f"\nPreflight failed: {exc.code}: {exc.message} Stopped: no API key was requested.", file=err)
        return EXIT_FATAL
    except Exception as exc:
        print(f"\nPreflight failed: unexpected {type(exc).__name__}. Stopped: no API key was requested.", file=err)
        return EXIT_FATAL
    print("Preflight passed.", file=out)

    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            secret = getpass_fn("Odoo API key for the dedicated read-only account, NOT the password (hidden): ")
        except getpass.GetPassWarning:
            print("Hidden input is not available here; stopping so the key is never echoed.", file=err)
            return EXIT_FATAL

    sf = make_session_factory(engine)
    counting = None
    try:
        try:
            transport = transport_factory(db, secret, uid)
            counting = _CountingProvider(OdooReadOnlyProvider(transport))
            service = SyncService(sf, counting, page_size=args.page_size, max_pages=MAX_PAGES, max_records=MAX_RECORDS)
            result = service.sync_model(MODEL, force_full=True)
        except (ProviderError, SyncRefused) as exc:
            print(f"\nStopped before any record was stored: {getattr(exc, 'code', 'refused')}.", file=err)
            return EXIT_FATAL
        except Exception as exc:  # never print an unexpected message: it could contain request details
            print(f"\nStopped: unexpected {type(exc).__name__}.", file=err)
            return EXIT_FATAL
        finally:
            secret = transport = None  # noqa: F841
        print("\n=== Result: ACTUAL Odoo TEST execution (not an offline test) ===", file=out)
        complete = result.status == "success"
        print(f"Status                              : {result.status.upper()}"
              + ("" if complete else "  <- NOT a complete synchronisation"), file=out)
        print(f"Error code                          : {result.error_code or 'none'}", file=out)
        print(f"Batches (search_read requests)      : {counting.batches}  (page size {args.page_size})", file=out)
        print(f"Purchase orders fetched             : {counting.fetched}", file=out)
        print(f"Stored (inserted + updated)         : {result.records_inserted + result.records_updated} "
              f"(inserted {result.records_inserted}, updated {result.records_updated})", file=out)
        print(f"Skipped / collapsed duplicates      : {counting.fetched - result.records_seen}", file=out)
        summarise_local(sf, settings.web_link_base, result.run_id, out)
        print("\nTransport was PLAIN HTTP, not encrypted. Revoke or rotate the API key you used.", file=out)
        print("Records deleted in Odoo are not removed locally. Press Refresh in the Purchase page to see the data.", file=out)
        return EXIT_OK if complete else EXIT_FATAL
    finally:
        secret = None  # noqa: F841


if __name__ == "__main__":
    sys.exit(main())
