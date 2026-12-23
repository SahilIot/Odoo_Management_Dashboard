"""Verify the field definitions of purchase.order on the internal TEST server over PLAIN HTTP. Metadata only.

    python3 -B scripts/verify_purchase_metadata_http.py                       (dry run: shows the plan, sends nothing)
    python3 -B scripts/verify_purchase_metadata_http.py --execute --json-out REPORT.json
    python3 -B scripts/verify_purchase_metadata_http.py --preflight-only     (keyless version check only)

TEST ONLY. The destination is pinned to exactly http://192.168.1.4:8080 and cannot be changed. Plain HTTP means
the database name, the user id and the API key cross the network WITHOUT ENCRYPTION and can be read by anyone on
the network path. You accepted that risk for the TEST server only (docs/test_http_transport_decision.md). Use a
dedicated read-only account and a dedicated API key, never the account password, and revoke the key afterwards.
For anything else use scripts/verify_purchase_metadata.py (HTTPS only). Production is never reachable from here.
This script has NOT been run against any server.

Exactly two requests are sent, in this order:
  1. common.version()        keyless: no credentials. Sent before you are asked for the API key.
  2. fields_get on purchase.order with these attributes: string, type, readonly, required, relation,
     selection, store, searchable, sortable.
No authenticate call is made (so no login is sent), and search_read, record reads, counts, access checks and
every other method are impossible: the transport (scripts/odoo_test_http.py) refuses them before any request.

--preflight-only: sends exactly ONE keyless request, common.version(), to the same pinned address and then
stops. It requires the same typed YES and the same typed risk sentence, an interactive terminal, and nothing
else: it never asks for a database name, a user id or an API key, never sends credentials, never calls
fields_get or any other method, never creates a report (--json-out is refused with it) and exits at once. It
shows whether the server answered and the version it reports. Use it first to prove the route works.

Every real run requires, in this order: --execute and --json-out, an interactive terminal, the typed database
name and user id, the typed word YES, and the typed sentence I ACCEPT PLAIN HTTP FOR TEST. The API key is
requested last, with hidden input. Nothing is read from files, environment variables or arguments, and nothing
is stored. The key and the database name are never printed, logged or saved, and error messages are fixed text.
The report file is created with exclusive creation and owner-only permissions, and holds field metadata only
(no key, no database name, no user id).

Limits: 60 seconds per request and for a whole reply; replies over 32 MB are refused; redirects are never
followed; the report records that the transport was NOT encrypted.

Exit codes: 0 all requested attributes obtained, 1 stopped or failed, 2 usage error,
3 finished but some requested attributes were unavailable.
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
import warnings
from typing import Callable

_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(_HERE), _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.sync.provider import ProviderError  # noqa: E402
from odoo_test_http import (MAX_RESPONSE_BYTES, MAX_UID, PINNED_BASE_URL, TIMEOUT_SECONDS,  # noqa: E402
                            OdooTestHttpTransport, fetch_version)
from verify_purchase_metadata import (EXIT_FATAL, EXIT_OK, EXIT_USAGE, FIELD_ATTRIBUTES, METHOD, MODEL,  # noqa: E402
                                      PendingReport, ReportError, analyse, check_report_destination,
                                      exit_code_for, render)

ACK_PHRASE = "I ACCEPT PLAIN HTTP FOR TEST"
MAX_UID_ATTEMPTS = 3
HTTP_RISK_NOTE = (
    "WARNING: PLAIN HTTP. Your database name, user id and API key will NOT be encrypted. Anyone who can capture "
    "traffic between this computer and the server can read them and use the key until it is revoked."
)


def parse_uid(raw: str) -> tuple[int | None, str | None]:
    """ASCII digits only, 1 to 2147483647, no sign, no leading zero, no spaces. Never raises."""
    text = raw.strip()
    if not text:
        return None, "A user id is required."
    if len(text) > 10 or not all(c in "0123456789" for c in text):
        return None, "The user id must be a whole number made of the digits 0-9 only."
    if text[0] == "0":
        return None, "The user id must be a positive whole number without a leading zero."
    value = int(text)
    if value > MAX_UID:
        return None, f"The user id must not be larger than {MAX_UID}."
    return value, None


def plan_lines() -> list[str]:
    return [
        f"Server       : {PINNED_BASE_URL}   (pinned; TEST server only; PLAIN HTTP, NOT ENCRYPTED)",
        "Requests that will be sent (2 in total):",
        "  1. POST /xmlrpc/2/common  version()   (keyless: no credentials; runs before the API key is requested)",
        f"  2. POST /xmlrpc/2/object  {METHOD} on {MODEL}, attributes {list(FIELD_ATTRIBUTES)}",
        "       carries the database name, your user id and your API key, in clear text.",
        "No authenticate call, no login, no password. No records are read, searched or counted. No other model or method.",
        f"Limits       : {TIMEOUT_SECONDS:g} s per request, {MAX_RESPONSE_BYTES // (1024 * 1024)} MB per reply, redirects never followed.",
        "Credentials  : typed at prompts only (API key hidden); never read from a file, environment or argument.",
    ]


def preflight_plan_lines() -> list[str]:
    return [
        f"Server       : {PINNED_BASE_URL}   (pinned; TEST server only; PLAIN HTTP, NOT ENCRYPTED)",
        "Requests that will be sent (1 in total):",
        "  1. POST /xmlrpc/2/common  version()   (keyless: NO credentials are sent or requested)",
        "Nothing else: no database name, no user id, no API key, no field definitions, no record reads, no report file.",
        f"Limits       : {TIMEOUT_SECONDS:g} s, {MAX_RESPONSE_BYTES // (1024 * 1024)} MB per reply, one attempt only, redirects never followed.",
    ]


def _run_preflight_only(input_fn, version_fn, out, err, require_tty) -> int:
    """Keyless version check and nothing more. It has no access to the key prompt, the transport or a report."""
    if require_tty and not sys.stdin.isatty():
        print("Run this in an interactive terminal so the typed confirmations cannot be scripted.", file=err)
        return EXIT_FATAL
    print("=== Preflight only (nothing has been sent yet) ===", file=out)
    for line in preflight_plan_lines():
        print(line, file=out)
    print("\n" + HTTP_RISK_NOTE, file=out)
    print("No credentials are involved in this check, but the version request itself is not encrypted.", file=out)
    if _ask("\nType YES to continue, anything else cancels: ", input_fn) != "YES":
        print("Cancelled. Nothing was sent.", file=out)
        return EXIT_FATAL
    if _ask(f"To accept the plain-HTTP risk for the TEST server, type exactly: {ACK_PHRASE}\n> ", input_fn) != ACK_PHRASE:
        print("The risk acknowledgment did not match. Stopped: nothing was sent.", file=out)
        return EXIT_FATAL
    print("\nChecking the server (keyless version request) ...", file=out)
    try:
        version = version_fn()
    except ProviderError as exc:
        print(f"\nConnection: FAILED. {exc.code}: {exc.message}", file=err)
        return EXIT_FATAL
    except Exception as exc:  # fixed text only: an unexpected message could contain request details
        print(f"\nConnection: FAILED. unexpected {type(exc).__name__}.", file=err)
        return EXIT_FATAL
    shown = version.get("server_version", "(not returned)")
    print("\nConnection: SUCCESS. The server answered the keyless version request over plain HTTP.", file=out)
    print(f"Odoo version reported: {shown}", file=out)
    for key in ("server_serie", "protocol_version"):
        if key in version:
            print(f"  {key}: {version[key]}", file=out)
    if not str(shown).startswith("17."):
        print("  NOTE: this is not an Odoo 17 version string. The Odoo 17 assumption is not confirmed.", file=out)
    print("\nPreflight finished. No credentials were requested or sent, no report was created, and nothing else "
          "was called.", file=out)
    return EXIT_OK


def _ask(prompt: str, input_fn: Callable[[str], str]) -> str:
    return input_fn(prompt).strip()


def main(argv=None, **kwargs) -> int:
    err = kwargs.get("err") or sys.stderr
    try:
        return _run(argv, **kwargs)
    except (EOFError, KeyboardInterrupt):
        print("\nInput ended or the run was interrupted. Stopped.", file=err)
        return EXIT_FATAL


def _run(argv=None, *, input_fn=input, getpass_fn=getpass.getpass, transport_factory=OdooTestHttpTransport,
         version_fn=fetch_version, out=None, err=None, require_tty=True) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    parser = argparse.ArgumentParser(description="Verify purchase.order metadata on the TEST server over plain HTTP "
                                                 "(dry run by default).")
    parser.add_argument("--execute", action="store_true", help="really send the 2 requests (default: dry run)")
    parser.add_argument("--json-out", metavar="PATH", help="new report file (required with --execute)")
    parser.add_argument("--preflight-only", action="store_true",
                        help="only the keyless version() check, then exit (no key, no user id, no report)")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return EXIT_USAGE

    if args.preflight_only:
        if args.json_out is not None:
            print("--preflight-only never creates a report; do not combine it with --json-out.", file=err)
            return EXIT_USAGE
        return _run_preflight_only(input_fn, version_fn, out, err, require_tty)

    if args.json_out is not None:
        try:
            check_report_destination(args.json_out)
        except ReportError as exc:
            print(str(exc), file=err)
            return EXIT_FATAL
    if not args.execute:
        for line in plan_lines():
            print(line, file=out)
        print("\n" + HTTP_RISK_NOTE, file=out)
        print("\nDry run: no prompts were shown and nothing was sent.", file=out)
        return EXIT_OK
    if args.json_out is None:
        print("--execute needs --json-out PATH so that the result is saved.", file=err)
        return EXIT_USAGE
    if require_tty and not sys.stdin.isatty():
        print("Run this in an interactive terminal so the API key can be typed with hidden input.", file=err)
        return EXIT_FATAL

    print("First a few details. Nothing is sent and no API key is requested until you confirm the plan.", file=out)
    db = _ask("Odoo TEST database name: ", input_fn)
    if not db:
        print("The database name is required. Stopped: nothing was sent.", file=err)
        return EXIT_FATAL
    uid = None
    for attempt in range(1, MAX_UID_ATTEMPTS + 1):
        uid, problem = parse_uid(input_fn("Odoo user id of the dedicated read-only account (a number): "))
        if problem is None:
            break
        print(problem, file=err)
        if attempt < MAX_UID_ATTEMPTS:
            print(f"Please try again ({MAX_UID_ATTEMPTS - attempt} attempt(s) left).", file=err)
    else:
        print("Too many invalid user ids. Stopped: no API key was requested and nothing was sent.", file=err)
        return EXIT_FATAL

    print("\n=== Plan (nothing has been sent yet) ===", file=out)
    for line in plan_lines():
        print(line, file=out)
    print("\n" + HTTP_RISK_NOTE, file=out)
    print("The user id above is checked only by Odoo; use the dedicated read-only account's id and its own API key,\n"
          "never the account password.", file=out)
    if _ask("\nType YES to continue, anything else cancels: ", input_fn) != "YES":
        print("Cancelled. Nothing was sent.", file=out)
        return EXIT_FATAL
    if _ask(f"To accept the plain-HTTP risk for the TEST server, type exactly: {ACK_PHRASE}\n> ", input_fn) != ACK_PHRASE:
        print("The risk acknowledgment did not match. Stopped: no API key was requested and nothing was sent.", file=out)
        return EXIT_FATAL

    print("\nChecking the server (keyless version request) ...", file=out)
    try:
        version = version_fn()
    except ProviderError as exc:
        print(f"\nPreflight failed: {exc.code}: {exc.message} Stopped: no API key was requested and nothing else "
              "was sent.", file=err)
        return EXIT_FATAL
    except Exception as exc:  # fixed text only
        print(f"\nPreflight failed: unexpected {type(exc).__name__}. Stopped: no API key was requested.", file=err)
        return EXIT_FATAL
    print("Preflight passed: the server answered the keyless version request.", file=out)

    report = PendingReport(args.json_out)
    try:
        try:
            report.prepare()
        except ReportError as exc:
            print(f"{exc} Stopped: no API key was requested and nothing else was sent.", file=err)
            return EXIT_FATAL
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                secret = getpass_fn("Odoo API key for the dedicated read-only account, NOT the password (hidden): ")
            except getpass.GetPassWarning:
                print("Hidden input is not available here; stopping so the key is never echoed.", file=err)
                return EXIT_FATAL
        try:
            transport = transport_factory(db, secret, uid)
            raw = transport.call(MODEL, METHOD, [], {"attributes": list(FIELD_ATTRIBUTES)})
            result = analyse(raw, PINNED_BASE_URL.split("//", 1)[1], version)
        except ProviderError as exc:
            print(f"\nStopped: {exc.code}: {exc.message}", file=err)
            return EXIT_FATAL
        except Exception as exc:  # never print an unexpected message: it could contain request details
            print(f"\nStopped: unexpected {type(exc).__name__}.", file=err)
            return EXIT_FATAL
        finally:
            secret = transport = None  # noqa: F841
        result["transport"] = {"scheme": "http", "encrypted": False, "pinned_address": PINNED_BASE_URL,
                               "environment": "TEST", "requests_sent": 2,
                               "note": "Plain HTTP: the database name, user id and API key were sent unencrypted."}
        result["request"]["requests_sent"] = 2
        result["preflight"] = "passed: keyless common.version() answered over plain HTTP (not encrypted)"
        result["report_label"] = ("TEST ENVIRONMENT METADATA REPORT (plain HTTP, NOT encrypted) - configured server; "
                                  "database contents not independently verified. Nothing here approves a field.")
        render(result, out)
        print("\nTransport: PLAIN HTTP, not encrypted. Revoke the API key you used when you are finished.", file=out)
        try:
            report.save(result)
        except ReportError as exc:
            print(f"\nThe results above were NOT saved. {exc}", file=err)
            return EXIT_FATAL
        print(f"\nField metadata saved to {args.json_out} (no key, database name or user id).", file=out)
        return exit_code_for(result)
    finally:
        report.discard()


if __name__ == "__main__":
    sys.exit(main())
