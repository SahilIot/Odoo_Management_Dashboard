
from __future__ import annotations
import argparse
import getpass
import os
import sys
import warnings
from collections import Counter

_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(_HERE), _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from odoo_test_http import PINNED_BASE_URL, fetch_version  # noqa: E402
from odoo_test_http_history import OdooTestHttpHistoryReader  # noqa: E402
from odoo_test_http_receipts import OdooTestHttpReceiptReader  # noqa: E402
from run_dev_server import _Refused  # noqa: E402
from sqlalchemy import func, select  # noqa: E402
from sync_purchase_orders_test import (  # noqa: E402
    EXIT_FATAL,
    EXIT_OK,
    EXIT_USAGE,
    EXPECTED_DATABASE,
    MAX_SCRIPT_PAGE_SIZE,
    _ask,
    _CountingProvider,
    check_database,
    load_config,
)
from verify_purchase_metadata_http import (  # noqa: E402
    ACK_PHRASE,
    HTTP_RISK_NOTE,
    MAX_UID_ATTEMPTS,
    parse_uid,
)

from app.auth.roles import Role  # noqa: E402
from app.auth.scope import DepartmentScope  # noqa: E402
from app.config import ConfigError  # noqa: E402
from app.db.session import make_engine, make_session_factory  # noqa: E402
from app.models.sync import SyncRun
from app.models.tracking import PickingReadyTracking  # noqa: E402
from app.purchases import dropship, nem_delays  # noqa: E402
from app.sync import reconcile
from app.sync.approved_fields import (  # noqa: E402
    QUALITY_MODELS,
    RECEIPT_MODELS,
    SYNC_APPROVED_FIELDS,
    SYNC_DOMAIN_FILTERS,
)
from app.sync.odoo_provider import OdooReadOnlyProvider  # noqa: E402
from app.sync.provider import ProviderError  # noqa: E402
from app.sync.reconcile import Approval
from app.sync.service import SyncRefused, SyncService  # noqa: E402

DEFAULT_PAGE_SIZE = 50                     # with the backorder link, some replies of 100 receipts are cut short by the server
MAX_PAGES, MAX_RECORDS = 6000, 300_000     # 6000 pages of 50 reach the record limit

RECONCILE_SWITCH = "SYNC_RECONCILIATION"
MODEL_SETS = {"receipts": RECEIPT_MODELS, "products": ("stock.move",), "quality": QUALITY_MODELS}
PAGE_SIZES = {"products": 100}              # product lines are short, so 100 of them fit in one reply


def plan_lines(page_size: int, models=RECEIPT_MODELS) -> list[str]:
    lines = [f"Destination : {PINNED_BASE_URL}  (Odoo TEST only, plain HTTP, pinned in code)",
             f"Database    : {EXPECTED_DATABASE}  (you must type it)"]
    for model in models:
        lines.append(f"Model       : {model}, read-only, filter {SYNC_DOMAIN_FILTERS.get(model, 'none (whole list)')}  fields: {', '.join(SYNC_APPROVED_FIELDS[model])}")
    if "stock.picking" in models:
        lines.append("History     : Ready Incoming QC NEM and NEI receipts only: message ids (search_read), then message_format over JSON-RPC.")
        lines.append("              Message text arrives in memory and is dropped at once: only id, date and status changes are used.")
    lines += [
        f"Requests    : 1 keyless version(); per model 1 fields_get then search_read pages of {page_size} rows (keyset paging by id)",
        "Odoo writes : none. No create, write, unlink, validate or confirm; no activities, attachments or employees; no message text is kept",
        "Local writes: odoo_records (upsert by Odoo id), sync_runs, sync_state, odoo_field_catalog in the local PostgreSQL",
        f"Limits      : at most {MAX_PAGES} pages and {MAX_RECORDS} records per model; hitting a limit is reported as PARTIAL, not success",
        "Environment : DASHBOARD_JWT_SECRET and DASHBOARD_DEV_DATABASE_URL must be set (names only; values never shown)"]
    return lines

def summarise_quality(sf, out) -> None:
    from datetime import datetime, timezone

    from app.models.tracking import AlertStageTracking
    from app.purchases import stage_aging
    scope = DepartmentScope.for_user(Role.ADMINISTRATOR, None)
    with sf() as session:
        tracked = session.scalar(select(func.count()).select_from(AlertStageTracking).where(
            reconcile.not_removed("quality.alert", AlertStageTracking.alert_id))) or 0
        listed = stage_aging.listing(session, scope, datetime.now(timezone.utc), 1, 1).total
    print(f"Incoming Quality Alerts tracked: {tracked}; in their current stage for 72 hours or more (not Solved): {listed}", file=out)

def summarise_local(sf, out) -> None:
    scope = DepartmentScope.for_user(Role.ADMINISTRATOR, None)
    with sf() as session:
        found = nem_delays.load(session, scope)
    print(f"PO Receipts NEM and NEI, Ready, Delay Count >= {nem_delays.MIN_DELAY_COUNT} (as the dashboard lists them): {len(found.receipts)}", file=out)
    if found.truncated:
        print("A record limit was reached: some rows were not read back.", file=out)
    with sf() as session:
        from datetime import datetime, timezone

        from app.purchases import incoming_qc
        tracked = session.scalar(select(func.count()).select_from(PickingReadyTracking).where(
            reconcile.not_removed("stock.picking", PickingReadyTracking.picking_id))) or 0
        ready = session.scalar(select(func.count()).select_from(PickingReadyTracking).where(PickingReadyTracking.last_state == "assigned",
            reconcile.not_removed("stock.picking", PickingReadyTracking.picking_id))) or 0
        now = datetime.now(timezone.utc)
        split = {company: incoming_qc.listing(session, scope, now, 1, 1, company) for company in ("NEM", "NEI")}
        dropships = dropship.load(session, scope)
    print(f"Incoming QC (NEM and NEI) tracked receipts: {tracked}; Ready now: {ready}", file=out)
    for company, page in split.items():
        print(f"  {company}: verified Ready for more than 48 hours: {page.total}; Historically Unverified: {page.unverified_total}", file=out)
    if dropships.synced:
        late = sum(1 for o in dropships.receipts if o.scheduled is not None and dropship.overdue_by(o, now) >= dropship.MIN_OVERDUE)
        print(f"NEI Dropship orders, open: {len(dropships.receipts)}; 24 hours or more past the Scheduled Date: {late}", file=out)
    else:
        print("NEI Dropship orders: not read yet; a complete receipt sync is needed", file=out)

def summarise_history(results, out) -> None:
    for _, result in results:
        h = getattr(result, "history", None)
        if h is None:
            continue
        print(f"Ready history: {h.targets} Ready receipt(s); stored as verified {h.written['verified']}; no status change "
              f"{h.written['no_change']}; Ready from another status {h.written['ready_from_other']}; nothing new {h.unchanged}; "
              f"skipped {h.written['skipped']}", file=out)
        for reason, count in sorted(h.problems.items()):
            print(f"  left unchanged, {reason}: {count}", file=out)
        if h.error_code:
            print(f"  History step stopped early: {h.error_code}. Stored times were kept; run the sync again.", file=out)

def _approve(sf, args, input_fn, out, err) -> tuple[Approval | None, bool]:
    if args.apply is None:
        return None, True
    with sf() as session:
        run = session.get(SyncRun, args.apply)
        model = run.model if run is not None else ""
        report = reconcile.approved_report(session, Approval(model, args.apply)) if run is not None else None
        if report is None or model not in MODEL_SETS[args.models]:
            print("That report cannot be applied: it must be the newest, unblocked report for a model in --models. "
                  "Nothing was done.", file=err)
            return None, False
        labelled = [i for i, label in report["items"] if label in reconcile.AUTOMATIC_LABELS]
        unknown = {i for i, label in report["items"] if label == "unknown"}
        if not args.unknown <= unknown:
            print("Every id in --unknown-ids must be listed as unknown in that report. Nothing was done.", file=err)
            return None, False
        print(f"\nReport {args.apply} for {model}:", file=out)
        remove_labelled = False
        if labelled:
            for line in reconcile.describe(session, model, report, only=set(labelled)):
                print("  " + line, file=out)
            if _ask(f"Type REMOVE {len(labelled)} to remove these archived or out-of-scope records: ",
                    input_fn) != f"REMOVE {len(labelled)}":
                print("Not confirmed. Nothing was done.", file=out)
                return None, False
            remove_labelled = True
        for record_id in sorted(args.unknown):
            for line in reconcile.describe(session, model, report, only={record_id}):
                print("\n  " + line, file=out)
            print("  Odoo did not return it: it may be deleted, or only hidden from the read-only user.", file=out)
            if _ask(f"Type REMOVE UNKNOWN {record_id} to remove it: ", input_fn) != f"REMOVE UNKNOWN {record_id}":
                print("Not confirmed. Nothing was done.", file=out)
                return None, False
    if not remove_labelled and not args.unknown:
        print("That report has nothing to remove without --unknown-ids.", file=out)
        return None, False
    return Approval(model, args.apply, remove_labelled, args.unknown), True

def print_reports(sf, results, out) -> None:
    for model, result in results:
        with sf() as session:
            run = session.get(SyncRun, result.run_id)
            report = run.reconcile_report if run is not None and run.reconcile_status else None
            if report is None:
                continue
            counts = Counter(label for _, label in report["items"])
            print(f"\nReconciliation report {result.run_id} for {model}: {run.reconcile_status.upper()}; cached "
                  f"{report['cached']}, returned {report['returned']}, not returned {report['candidates']} "
                  f"(archived {counts['archived']}, out of scope {counts['out_of_scope']}, unknown {counts['unknown']}); "
                  f"removed {report['removed']}", file=out)
            if report["blocked"]:
                print(f"  Nothing can be removed from this report: {report['blocked']}", file=out)
            if report["refused"]:
                print(f"  The approval was NOT applied: {report['refused']}", file=out)
            if report["large"]:
                print("  WARNING: an unusually large share of the cache was not returned. Check before applying.", file=out)
            for line in reconcile.describe(session, model, report):
                print("  " + line, file=out)

def main(argv=None, **kwargs) -> int:
    err = kwargs.get("err") or sys.stderr
    try:
        return _run(argv, **kwargs)
    except (EOFError, KeyboardInterrupt):
        print("\nInput ended or the run was interrupted. Stopped.", file=err)
        return EXIT_FATAL

def _run(argv=None, *, input_fn=input, getpass_fn=getpass.getpass, transport_factory=OdooTestHttpReceiptReader, version_fn=fetch_version,
         engine_factory=make_engine, environ=None, out=None, err=None, require_tty=True, history_factory=OdooTestHttpHistoryReader) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    parser = argparse.ArgumentParser(description="Manual TEST-only goods-receipt synchronisation (dry run by default).")
    parser.add_argument("--execute", action="store_true", help="really contact the Odoo TEST server (default: dry run)")
    parser.add_argument("--models", choices=sorted(MODEL_SETS), default="receipts",
                        help="receipts (default): stock.picking and stock.move; products: stock.move only, to finish or repeat the product lines; quality: quality.alert.stage and quality.alert (Incoming QC NEM stage aging)")
    parser.add_argument("--apply", type=int, metavar="REPORT", help="remove the archived and out-of-scope records listed in this report")
    parser.add_argument("--unknown-ids", help="with --apply: also remove these unknown record ids, confirmed one by one, e.g. 12,15")
    parser.add_argument("--page-size", type=int, help=f"rows per request, 1-{MAX_SCRIPT_PAGE_SIZE} (default {DEFAULT_PAGE_SIZE}; products {PAGE_SIZES['products']})")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return EXIT_USAGE
    if args.page_size is None:
        args.page_size = PAGE_SIZES.get(args.models, DEFAULT_PAGE_SIZE)
    if not 1 <= args.page_size <= MAX_SCRIPT_PAGE_SIZE:
        print(f"--page-size must be between 1 and {MAX_SCRIPT_PAGE_SIZE}.", file=err)
        return EXIT_USAGE
    args.unknown = frozenset()
    if args.unknown_ids is not None:
        parts = args.unknown_ids.split(",")
        if args.apply is None or not all(x.strip().isascii() and x.strip().isdigit() and int(x) > 0 for x in parts):
            print("--unknown-ids needs --apply and a comma-separated list of record ids.", file=err)
            return EXIT_USAGE
        args.unknown = frozenset(int(x) for x in parts)
    if args.apply is not None and (os.environ if environ is None else environ).get(RECONCILE_SWITCH) != "enabled":
        print(f"Removal is off. Set {RECONCILE_SWITCH}=enabled to use --apply. Nothing was done.", file=err)
        return EXIT_USAGE
    if not args.execute:
        for line in plan_lines(args.page_size, MODEL_SETS[args.models]):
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
        return _interactive(args, engine, input_fn, getpass_fn, transport_factory, version_fn, out, err, history_factory)
    finally:
        engine.dispose()

def _interactive(args, engine, input_fn, getpass_fn, transport_factory, version_fn, out, err, history_factory) -> int:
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
    for line in plan_lines(args.page_size, MODEL_SETS[args.models]):
        print(line, file=out)
    print("\n" + HTTP_RISK_NOTE, file=out)
    if _ask("\nType YES to continue, anything else cancels: ", input_fn) != "YES":
        print("Cancelled. Nothing was sent.", file=out)
        return EXIT_FATAL
    if _ask(f"To accept the plain-HTTP risk for the TEST server, type exactly: {ACK_PHRASE}\n> ", input_fn) != ACK_PHRASE:
        print("The risk acknowledgment did not match. Stopped: no API key was requested and nothing was sent.", file=out)
        return EXIT_FATAL
    approval, proceed = _approve(make_session_factory(engine), args, input_fn, out, err)
    if not proceed:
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
            history = history_factory(db, secret, uid) if "stock.picking" in MODEL_SETS[args.models] else None
            service = SyncService(sf, counting, page_size=args.page_size, max_pages=MAX_PAGES, max_records=MAX_RECORDS,
                                  history_provider=history)
            results = []
            models = list(MODEL_SETS[args.models])           # receipts first, then their products (quality: the stage list, then the alerts)
            if approval is not None:                          # the approved model goes last: the others must succeed first
                models.sort(key=lambda m: m == approval.model)
            for model in models:
                result = service.sync_model(model, force_full=True, reconcile=True, approval=approval)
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
            secret = transport = history = service = None  # noqa: F841
        print("\n=== Result: ACTUAL Odoo TEST execution (not an offline test) ===", file=out)
        for model, result in results:
            complete = result.status == "success"
            ok = ok and complete
            print(f"{model}: {result.status.upper()}" + ("" if complete else "  <- NOT a complete synchronisation")
                  + f"  error={result.error_code or 'none'}  stored={result.records_inserted + result.records_updated} "
                  f"(inserted {result.records_inserted}, updated {result.records_updated})  pages={result.pages_fetched}", file=out)
            if not complete and getattr(result, "error_message", None):
                print(f"    reason: {result.error_message}", file=out)      # fixed text from the provider; never record values
        print_reports(sf, results, out)
        summarise_history(results, out)
        (summarise_quality if args.models == "quality" else summarise_local)(sf, out)
        print("\nTransport was PLAIN HTTP, not encrypted. Revoke or rotate the API key you used.", file=out)
        print("Records deleted in Odoo are not removed locally without your approval. Press Refresh in the dashboard to see the data.", file=out)
        return EXIT_OK if ok else EXIT_FATAL
    finally:
        secret = None  # noqa: F841


if __name__ == "__main__":
    sys.exit(main())
