"""MANUAL, TEST-ONLY synchronisation of Odoo goods receipts (``stock.picking`` and ``stock.move``) into the local dashboard database.

Dry run by default: with no options it prints the plan and does nothing (no prompt, no network, no database).
``--execute`` performs ONE full synchronisation of each model, interactively, exactly like ``sync_purchase_orders_test.py``:
local database check first, then the database name and user id, then ``YES`` and ``I ACCEPT PLAIN HTTP FOR TEST`` (the connection
is NOT encrypted), the keyless ``common.version()`` request, and only then the API key with hidden input.

Odoo side (TEST only, pinned to http://192.168.1.4:8080): models ``stock.picking`` and ``stock.move`` only, INCOMING operations only
(the filter ``picking_type_code = 'incoming'`` is fixed in code and cannot be changed), ``fields_get`` once per model and
``search_read`` pages with exactly the approved fields. Nothing is created, changed, validated or deleted in Odoo; no chatter,
attachment or employee data is read. Local side: upserts into ``odoo_records``, so running it again is safe. Records deleted in
Odoo are NOT removed here. The summary prints counts only: no receipt numbers, suppliers or products, and no credentials.

Environment variable NAMES used (values are never printed): DASHBOARD_JWT_SECRET, DASHBOARD_DEV_DATABASE_URL (no password in it).
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
import warnings

_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(_HERE), _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.auth.roles import Role  # noqa: E402
from app.auth.scope import DepartmentScope  # noqa: E402
from app.config import ConfigError  # noqa: E402
from sqlalchemy import func, select  # noqa: E402
from app.models.tracking import PickingReadyTracking  # noqa: E402
from app.db.session import make_engine, make_session_factory  # noqa: E402
from app.purchases import nem_delays  # noqa: E402
from app.sync.approved_fields import RECEIPT_APPROVED_FIELDS, RECEIPT_DOMAIN_FILTERS, RECEIPT_MODELS  # noqa: E402
from app.sync.odoo_provider import OdooReadOnlyProvider  # noqa: E402
from app.sync.provider import ProviderError  # noqa: E402
from app.sync.service import SyncRefused, SyncService  # noqa: E402
from odoo_test_http import PINNED_BASE_URL, fetch_version  # noqa: E402
from odoo_test_http_receipts import OdooTestHttpReceiptReader  # noqa: E402
from run_dev_server import _Refused  # noqa: E402
from sync_purchase_orders_test import (EXIT_FATAL, EXIT_OK, EXIT_USAGE, EXPECTED_DATABASE, DEFAULT_PAGE_SIZE,  # noqa: E402
                                       MAX_SCRIPT_PAGE_SIZE, _ask, _CountingProvider, check_database, load_config)
from verify_purchase_metadata_http import ACK_PHRASE, HTTP_RISK_NOTE, MAX_UID_ATTEMPTS, parse_uid  # noqa: E402

MAX_PAGES, MAX_RECORDS = 2000, 300_000


def plan_lines(page_size: int) -> list[str]:
    lines = [f"Destination : {PINNED_BASE_URL}  (Odoo TEST only, plain HTTP, pinned in code)",
             f"Database    : {EXPECTED_DATABASE}  (you must type it)"]
    for model in RECEIPT_MODELS:
        lines.append(f"Model       : {model}, read-only, filter {RECEIPT_DOMAIN_FILTERS[model]}  fields: {', '.join(RECEIPT_APPROVED_FIELDS[model])}")
    lines += [
        f"Requests    : 1 keyless version(); per model 1 fields_get then search_read pages of {page_size} rows (keyset paging by id)",
        "Odoo writes : none. No create, write, unlink, validate or confirm; no other model; no chatter, activities, attachments or employees",
        "Local writes: odoo_records (upsert by Odoo id), sync_runs, sync_state, odoo_field_catalog in the local PostgreSQL",
        f"Limits      : at most {MAX_PAGES} pages and {MAX_RECORDS} records per model; hitting a limit is reported as PARTIAL, not success",
        "Environment : DASHBOARD_JWT_SECRET and DASHBOARD_DEV_DATABASE_URL must be set (names only; values never shown)"]
    return lines


def summarise_local(sf, out) -> None:
    scope = DepartmentScope.for_user(Role.ADMINISTRATOR, None)
    with sf() as session:
        found = nem_delays.load(session, scope)
    print(f"PO Receipts NEM, Ready, Delay Count >= {nem_delays.MIN_DELAY_COUNT} (as the dashboard lists them): {len(found.receipts)}", file=out)
    if found.truncated:
        print("A record limit was reached: some rows were not read back.", file=out)
    with sf() as session:
        from datetime import datetime, timezone
        from app.purchases import incoming_qc
        tracked = session.scalar(select(func.count()).select_from(PickingReadyTracking)) or 0
        ready = session.scalar(select(func.count()).select_from(PickingReadyTracking).where(PickingReadyTracking.last_state == "assigned")) or 0
        listed = incoming_qc.listing(session, scope, datetime.now(timezone.utc), 1, 1).total
    print(f"Incoming QC NEM tracked receipts: {tracked}; Ready now: {ready}; observed Ready for 48 hours or more: {listed}", file=out)


def main(argv=None, **kwargs) -> int:
    err = kwargs.get("err") or sys.stderr
    try:
        return _run(argv, **kwargs)
    except (EOFError, KeyboardInterrupt):
        print("\nInput ended or the run was interrupted. Stopped.", file=err)
        return EXIT_FATAL


def _run(argv=None, *, input_fn=input, getpass_fn=getpass.getpass, transport_factory=OdooTestHttpReceiptReader, version_fn=fetch_version,
         engine_factory=make_engine, environ=None, out=None, err=None, require_tty=True) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    parser = argparse.ArgumentParser(description="Manual TEST-only goods-receipt synchronisation (dry run by default).")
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
        return _interactive(args, engine, input_fn, getpass_fn, transport_factory, version_fn, out, err)
    finally:
        engine.dispose()


def _interactive(args, engine, input_fn, getpass_fn, transport_factory, version_fn, out, err) -> int:
    print("Local database check passed. Nothing has been sent to Odoo yet.", file=out)
    db = _ask("Odoo TEST database name: ", input_fn)
    if db != EXPECTED_DATABASE:
        print(f"The database name must be exactly {EXPECTED_DATABASE}. Stopped: nothing was sent.", file=err)
        return EXIT_FATAL
    uid = None
    for _attempt in range(MAX_UID_ATTEMPTS):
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
    ok = True
    try:
        try:
            transport = transport_factory(db, secret, uid)
            counting = _CountingProvider(OdooReadOnlyProvider(transport))
            service = SyncService(sf, counting, page_size=args.page_size, max_pages=MAX_PAGES, max_records=MAX_RECORDS)
            results = []
            for model in RECEIPT_MODELS:                     # receipts first, then their products
                result = service.sync_model(model, force_full=True)
                results.append((model, result))
                if result.status != "success":
                    break
        except (ProviderError, SyncRefused) as exc:
            print(f"\nStopped before any record was stored: {getattr(exc, 'code', 'refused')}.", file=err)
            return EXIT_FATAL
        except Exception as exc:  # never print an unexpected message: it could contain request details
            print(f"\nStopped: unexpected {type(exc).__name__}.", file=err)
            return EXIT_FATAL
        finally:
            secret = transport = None  # noqa: F841
        print("\n=== Result: ACTUAL Odoo TEST execution (not an offline test) ===", file=out)
        for model, result in results:
            complete = result.status == "success"
            ok = ok and complete
            print(f"{model}: {result.status.upper()}" + ("" if complete else "  <- NOT a complete synchronisation")
                  + f"  error={result.error_code or 'none'}  stored={result.records_inserted + result.records_updated} "
                  f"(inserted {result.records_inserted}, updated {result.records_updated})  pages={result.pages_fetched}", file=out)
            if not complete and getattr(result, "error_message", None):
                print(f"    reason: {result.error_message}", file=out)      # fixed text from the provider; never record values
        summarise_local(sf, out)
        print("\nTransport was PLAIN HTTP, not encrypted. Revoke or rotate the API key you used.", file=out)
        print("Records deleted in Odoo are not removed locally. Press Refresh in the PO Receipt NEM delays section to see the data.", file=out)
        return EXIT_OK if ok else EXIT_FATAL
    finally:
        secret = None  # noqa: F841


if __name__ == "__main__":
    sys.exit(main())
