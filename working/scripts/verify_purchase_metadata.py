"""Verify the field definitions of ONE Odoo model, purchase.order, over HTTPS. Metadata only.

    python3 -B scripts/verify_purchase_metadata.py                        (dry run: shows the plan, sends nothing)
    python3 -B scripts/verify_purchase_metadata.py --execute --json-out REPORT.json

Nothing is sent unless --execute is given. This script has NOT been run against any server.

What it sends (see plan_lines(); that text is also what the dry run prints):
  1. common.version()                                - the keyless preflight. No credentials are sent.
  2. common.authenticate(database, login, API key)   - required by the transport; Odoo may log a login entry.
  3. fields_get on purchase.order, asking for exactly these attributes:
     string, type, readonly, required, relation, selection, store, searchable, sortable.
The preflight runs BEFORE the API key is requested. It proves that the HTTPS address answers and that its
certificate chain and host name verify, using the same verifying TLS context as the transport
(app.sync.rpc_transport.build_tls_context: certificate required, host name checked, TLS 1.2 or newer). If it
fails, the run stops: no key is requested, no report file is created and nothing else is sent.
It reads no records, counts nothing, searches nothing and checks no create/write/delete permission.

Transport and credentials:
  * The credentialed calls use only app.sync.rpc_transport.OdooXmlRpcTransport. It refuses any address that is not https://,
    verifies the certificate chain and the host name, and allows only fields_get / search_read on the five
    approved models. This script can only ever ask for fields_get on purchase.order.
  * The old verification script and the old connector are not used, and the plain-HTTP test address is
    refused because the scheme must be https.
  * The server address, database name, login and API key are typed at prompts (the key with hidden input).
    Nothing is read from files, environment variables or arguments. The key is never printed, logged, stored
    or put in a report or an error message; error messages are fixed text.
  * This script cannot tell a test server from a production server. You confirm that the address is the TEST
    server by typing TEST. Use a dedicated test account.

Report file (--json-out): created with exclusive creation (an existing file or link is never overwritten or
followed), owner-only permissions (0600). It holds field metadata and the host name only: no key, no login,
no database name.

Exit codes: 0 all requested attributes obtained, 1 stopped or failed, 2 usage error,
3 finished but some requested attributes were unavailable.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import socket
import ssl
import stat
import sys
import warnings
import xmlrpc.client
from typing import Any, Callable
from urllib.parse import urlsplit
from xml.parsers.expat import ExpatError

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from app.sync.approved_fields import FORBIDDEN_FIELD_TYPES, FORBIDDEN_RELATIONS  # noqa: E402
from app.sync.provider import ProviderError  # noqa: E402
from app.sync.rpc_transport import DEFAULT_TIMEOUT, OdooXmlRpcTransport, build_tls_context  # noqa: E402
from app.sync.transport import InsecureTransportError, require_secure_transport  # noqa: E402

MODEL = "purchase.order"
METHOD = "fields_get"
COMMON_PATH = "/xmlrpc/2/common"
VERSION_KEYS = ("server_version", "server_version_info", "server_serie", "protocol_version")
FIELD_ATTRIBUTES = ("string", "type", "readonly", "required", "relation", "selection", "store", "searchable",
                    "sortable")
RELATIONAL_TYPES = frozenset({"many2one", "one2many", "many2many"})
BOOLEAN_ATTRIBUTES = frozenset({"readonly", "required", "store", "searchable", "sortable"})
EXPECTED_STATES = ("draft", "sent", "to approve", "purchase", "done", "cancel")  # the owner's decision, to be compared
REPORT_FILE_MODE = 0o600
EXIT_OK, EXIT_FATAL, EXIT_USAGE, EXIT_PARTIAL = 0, 1, 2, 3
MAX_FIELDS = 5000

# Fields proposed in the Phase 6A report. They are CANDIDATES: nothing is approved by being listed here.
# The expected type is my unverified expectation; the script reports what the server says.
CANDIDATE_FIELDS: dict[str, str] = {
    "name": "char", "partner_id": "many2one", "date_order": "datetime", "date_planned": "datetime",
    "user_id": "many2one", "state": "selection", "amount_total": "monetary", "currency_id": "many2one",
    "write_date": "datetime", "activity_state": "selection", "activity_date_deadline": "date",
}

NOT_VERIFIED = (
    "Whether the account can read purchase.order records (no access check is made).",
    "Record rules: which orders the account can see.",
    "Any create, write or delete permission (deliberately not checked).",
    "Any record content, record count, or the date and time format of values (no records are read).",
    "Whether the user id belongs to the login (the transport authenticates with the login itself).",
    "Fields added or changed after this run, or differences between the test and production databases.",
    "Any field not listed in this report: absence from the report means absence from this server's answer.",
    "Approval: nothing in this report approves a field. The owner approves fields separately.",
)


class ReportError(Exception):
    """Fixed-text problem with the report file."""


# ---- address ------------------------------------------------------------------------------------------
def parse_https_base_url(text: str) -> tuple[str | None, str | None]:
    """Return (canonical https base address, None) or (None, fixed message). Never raises, never echoes the input."""
    text = text.strip()
    if not text:
        return None, "The server address is required."
    try:
        require_secure_transport(text)
        parts = urlsplit(text)
        parts.port  # noqa: B018 - raises ValueError on a bad port
    except InsecureTransportError as exc:
        return None, str(exc)
    except ValueError:
        return None, "The server address is malformed."
    if parts.path not in ("", "/") or parts.query or parts.fragment or any(c.isspace() or ord(c) < 32 for c in text):
        return None, "The server address must be a plain base address such as https://host (no path or query)."
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return None, "The server address must name a host."
    shown = f"[{host}]" if ":" in host else host
    return f"https://{shown}" + (f":{parts.port}" if parts.port is not None else ""), None


# ---- keyless preflight ----------------------------------------------------------------------------------
class _VerifyingTransport(xmlrpc.client.SafeTransport):
    """HTTPS transport with the project's verifying TLS context and a time limit. Nothing else."""

    def __init__(self, timeout: float):
        super().__init__(context=build_tls_context())
        self._timeout = timeout

    def make_connection(self, host):  # type: ignore[override]
        conn = super().make_connection(host)
        conn.timeout = self._timeout
        return conn


def _clean_version(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ProviderError("bad_response", "The version reply had an unexpected shape.")
    out: dict[str, Any] = {}
    for key in VERSION_KEYS:
        value = raw.get(key)
        if isinstance(value, str) and len(value) <= 100:
            out[key] = value
        elif isinstance(value, int) and not isinstance(value, bool):
            out[key] = value
        elif isinstance(value, list) and len(value) <= 10 and all(
                (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, str) and len(v) <= 50) for v in value):
            out[key] = list(value)
    if not out:
        raise ProviderError("bad_response", "The version reply held none of the expected entries.")
    return out


def version_preflight(base_url: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """Keyless common.version() over verified HTTPS. Takes no credentials: none exist in this function.

    Raises ProviderError with fixed text only. The server's own text is never copied into a message.
    """
    try:
        require_secure_transport(base_url)
    except InsecureTransportError:
        raise ProviderError("insecure_transport", "Credentials and requests may only use HTTPS.") from None
    try:
        proxy = xmlrpc.client.ServerProxy(base_url.rstrip("/") + COMMON_PATH, transport=_VerifyingTransport(timeout),
                                          allow_none=False)
        return _clean_version(proxy.version())
    except ProviderError:
        raise
    except ssl.SSLError:
        raise ProviderError("tls_failed", "The secure connection could not be verified (certificate or TLS error).") from None
    except (socket.timeout, TimeoutError):
        raise ProviderError("timeout", "The Odoo request timed out.") from None
    except socket.gaierror:
        raise ProviderError("host_unresolved", "The host name could not be resolved.") from None
    except xmlrpc.client.ProtocolError as err:
        raise ProviderError("http_status", f"The server answered HTTP {int(err.errcode)}; is this the Odoo address?") from None
    except xmlrpc.client.Fault:
        raise ProviderError("api_error", "The Odoo API returned an error.") from None
    except (ExpatError, xmlrpc.client.ResponseError):
        raise ProviderError("bad_response", "The Odoo response could not be read.") from None
    except OSError:
        raise ProviderError("connection_failed", "The Odoo server could not be reached.") from None


# ---- report file ----------------------------------------------------------------------------------------
def check_report_destination(path_text: str) -> str:
    """Return the destination path if a new file could be created there. Creates nothing. Raises ReportError."""
    if not isinstance(path_text, str) or not path_text.strip() or "\x00" in path_text:
        raise ReportError("The report path is empty or invalid.")
    dest = os.path.abspath(os.path.expanduser(path_text))
    folder, name = os.path.split(dest)
    if not name or name in (".", ".."):
        raise ReportError("The report path must name a file.")
    if not os.path.isdir(folder):
        raise ReportError("The report folder does not exist.")
    if os.path.lexists(dest):
        raise ReportError("The report file already exists. Choose a new name; nothing is overwritten.")
    if not os.access(folder, os.W_OK | os.X_OK):
        raise ReportError("The report folder is not writable.")
    return dest


class PendingReport:
    """Creates the file exclusively BEFORE any key is requested, fills it on success, removes it on failure."""

    def __init__(self, path_text: str):
        self._dest = check_report_destination(path_text)
        self._fd: int | None = None
        self._ident: tuple[int, int] | None = None

    def prepare(self) -> None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(self._dest, flags, REPORT_FILE_MODE)
        except FileExistsError:
            raise ReportError("The report file already exists. Choose a new name; nothing is overwritten.") from None
        except OSError as exc:
            raise ReportError(f"The report file could not be created ({type(exc).__name__}).") from None
        try:
            os.fchmod(fd, REPORT_FILE_MODE)
            info = os.fstat(fd)
        except OSError as exc:
            os.close(fd)
            self._remove()
            raise ReportError(f"The report file could not be prepared ({type(exc).__name__}).") from None
        self._fd, self._ident = fd, (info.st_dev, info.st_ino)

    def save(self, result: dict) -> None:
        if self._fd is None:
            raise ReportError("The report file was not prepared.")
        fd, self._fd = self._fd, None
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(result, fh, indent=2, sort_keys=True, ensure_ascii=True)
                fh.flush()
                os.fsync(fh.fileno())
        except (OSError, TypeError, ValueError):
            self._remove()
            raise ReportError("The report could not be written; the file was removed.") from None

    def discard(self) -> None:
        """Called at the end of every run. A file that was never filled is removed."""
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
            self._remove()

    def _remove(self) -> None:
        try:
            info = os.lstat(self._dest)
            if stat.S_ISREG(info.st_mode) and self._ident == (info.st_dev, info.st_ino):
                os.remove(self._dest)
        except OSError:
            pass


# ---- analysis (pure functions) ----------------------------------------------------------------------------
def clean_field(spec: Any) -> dict[str, Any]:
    """Keep only requested attributes that arrived with a well-formed value. Anything else counts as unavailable."""
    out: dict[str, Any] = {}
    if not isinstance(spec, dict):
        return out
    for attr in FIELD_ATTRIBUTES:
        if attr not in spec:
            continue
        value = spec[attr]
        if attr in BOOLEAN_ATTRIBUTES:
            if isinstance(value, bool):
                out[attr] = value
        elif attr == "selection":
            if isinstance(value, list) and all(isinstance(p, (list, tuple)) and len(p) == 2
                                               and all(isinstance(x, str) for x in p) for p in value):
                out[attr] = [[p[0], p[1]] for p in value]
        elif isinstance(value, str) and value:
            out[attr] = value
    return out


def _applicable(attr: str, field: dict[str, Any]) -> bool:
    if attr == "relation":
        return field.get("type") in RELATIONAL_TYPES
    if attr == "selection":
        return field.get("type") == "selection"
    return True


def attribute_coverage(fields: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """For each requested attribute: how many fields it applies to, how many returned it, and a plain status.

    "relation" applies to relational fields only and "selection" to selection fields only; every other
    attribute applies to every field. A field whose "type" was not returned counts as unavailable for
    "relation" and "selection" because their applicability cannot be decided.
    """
    coverage: dict[str, dict[str, Any]] = {}
    for attr in FIELD_ATTRIBUTES:
        applicable = returned = 0
        for field in fields.values():
            if _applicable(attr, field):
                applicable += 1
                returned += attr in field
        missing = applicable - returned
        if applicable == 0:
            status = "no field it applies to was returned"
        elif returned == applicable:
            status = "returned for every field it applies to"
        elif returned == 0:
            status = "NOT RETURNED: unavailable, not verified"
        else:
            status = f"PARTLY returned: unavailable for {missing} of {applicable} fields, not verified for those"
        coverage[attr] = {"applicable_fields": applicable, "returned_for": returned, "unavailable_for": missing,
                          "status": status}
    return coverage


def state_comparison(fields: dict[str, dict[str, Any]]) -> dict[str, Any]:
    state = fields.get("state")
    values = state.get("selection") if isinstance(state, dict) else None
    if not values:
        return {"checked": False, "reason": "The state field or its selection values were not returned.",
                "expected": list(EXPECTED_STATES)}
    observed = [pair[0] for pair in values]
    return {"checked": True, "observed": observed, "expected": list(EXPECTED_STATES),
            "expected_but_missing": [s for s in EXPECTED_STATES if s not in observed],
            "present_but_not_in_decision": [s for s in observed if s not in EXPECTED_STATES]}


def candidate_review(fields: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    review: dict[str, dict[str, Any]] = {}
    for name, expected_type in CANDIDATE_FIELDS.items():
        field = fields.get(name)
        if field is None:
            review[name] = {"present": False, "expected_type": expected_type}
            continue
        notes = []
        if field.get("type") is None:
            notes.append("type not returned")
        elif field["type"] != expected_type:
            notes.append(f"type differs from expectation ({expected_type})")
        if field.get("relation") in FORBIDDEN_RELATIONS:
            notes.append("relation is forbidden for storage")
        if field.get("type") in FORBIDDEN_FIELD_TYPES:
            notes.append("field type is forbidden for storage")
        for attr in ("store", "searchable", "sortable"):
            if attr not in field:
                notes.append(f"{attr} not returned")
        review[name] = {"present": True, "expected_type": expected_type, "observed": dict(field), "notes": notes}
    return review


def analyse(raw: Any, host: str, version: dict[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(raw, dict) or not raw or len(raw) > MAX_FIELDS or not all(isinstance(k, str) for k in raw):
        raise ProviderError("bad_response", "The field definitions reply had an unexpected shape.")
    fields = {name: clean_field(spec) for name, spec in raw.items()}
    coverage = attribute_coverage(fields)
    return {
        "report_label": "TEST ENVIRONMENT METADATA REPORT - configured server; database contents not independently "
                        "verified. Nothing here approves a field.",
        "model": MODEL,
        "server_host": host,
        "server_version": version,
        "preflight": "passed: keyless common.version() answered over verified HTTPS" if version else "not recorded",
        "request": {"requests_sent": 3 if version else None, "method": METHOD, "requested_attributes": list(FIELD_ATTRIBUTES), "records_read": 0},
        "field_count": len(fields),
        "attribute_coverage": coverage,
        "attributes_fully_returned": [a for a, c in coverage.items() if c["unavailable_for"] == 0 and c["applicable_fields"]],
        "attributes_unavailable": [a for a, c in coverage.items() if c["unavailable_for"] > 0 or c["applicable_fields"] == 0],
        "state_values": state_comparison(fields),
        "candidates": candidate_review(fields),
        "fields_with_forbidden_relation": sorted(n for n, f in fields.items() if f.get("relation") in FORBIDDEN_RELATIONS),
        "fields_with_forbidden_type": sorted(n for n, f in fields.items() if f.get("type") in FORBIDDEN_FIELD_TYPES),
        "fields": fields,
        "not_verified": list(NOT_VERIFIED),
    }


def exit_code_for(result: dict) -> int:
    return EXIT_PARTIAL if result["attributes_unavailable"] else EXIT_OK


# ---- text ----------------------------------------------------------------------------------------------
def plan_lines(host: str | None = None) -> list[str]:
    return [
        f"Server       : {host or '(typed at a prompt; must be https://)'}",
        "Requests that will be sent (3 in total):",
        "  1. POST /xmlrpc/2/common  version()   (preflight: NO credentials; runs before the API key is requested;",
        "       the certificate chain and host name must verify, or the run stops)",
        "  2. POST /xmlrpc/2/common  authenticate(database, login, API key)",
        "       needed by the transport; Odoo may record a login entry. Sent over HTTPS only.",
        f"  3. POST /xmlrpc/2/object  {METHOD} on {MODEL}, attributes {list(FIELD_ATTRIBUTES)}",
        "No records are read, searched or counted. No create/write/unlink check is made. No other model is touched.",
        "Credentials: typed at prompts only (API key hidden); never read from a file, environment or argument.",
    ]


def render(result: dict, out) -> None:
    p = lambda s="": print(s, file=out)  # noqa: E731
    version = result.get("server_version")
    if version:
        shown = version.get("server_version", "(not returned)")
        p(f"\nServer version reported (keyless preflight): {shown}")
        if not str(shown).startswith("17."):
            p("  NOTE: this is not an Odoo 17 version string. The Odoo 17 assumption is not confirmed.")
    p(f"\n=== {MODEL}: {result['field_count']} fields returned by {result['server_host']} ===")
    p("Requested attributes and what came back:")
    for attr, c in result["attribute_coverage"].items():
        p(f"  {attr:<11} {c['returned_for']:>4} of {c['applicable_fields']:<4} {c['status']}")
    if result["attributes_unavailable"]:
        p("UNAVAILABLE (not verified): " + ", ".join(result["attributes_unavailable"]))
    else:
        p("All requested attributes were returned wherever they apply.")
    sv = result["state_values"]
    p("\nState values:")
    if sv["checked"]:
        p("  observed: " + ", ".join(sv["observed"]))
        p("  expected by the owner's decision but not returned: " + (", ".join(sv["expected_but_missing"]) or "none"))
        p("  returned but not in the decision: " + (", ".join(sv["present_but_not_in_decision"]) or "none"))
    else:
        p("  not checked: " + sv["reason"])
    p("\nCandidate fields (candidates only; none is approved):")
    for name, c in result["candidates"].items():
        if not c["present"]:
            p(f"  {name:<24} NOT FOUND on this server")
            continue
        o = c["observed"]
        flags = " ".join(f"{k}={'?' if k not in o else o[k]}" for k in ("store", "searchable", "sortable", "readonly"))
        p(f"  {name:<24} type={o.get('type', '?')}" + (f" -> {o['relation']}" if "relation" in o else "")
          + f"  {flags}" + (f"  [{'; '.join(c['notes'])}]" if c["notes"] else ""))
    p(f"\nFields with a forbidden relation: {len(result['fields_with_forbidden_relation'])}; "
      f"with a forbidden type (binary/html): {len(result['fields_with_forbidden_type'])}.")
    p("\nNot verified by this run:")
    for line in result["not_verified"]:
        p("  - " + line)


# ---- main ------------------------------------------------------------------------------------------------
def _ask(prompt: str, input_fn: Callable[[str], str]) -> str:
    return input_fn(prompt).strip()


def main(argv=None, **kwargs) -> int:
    err = kwargs.get("err") or sys.stderr
    try:
        return _run(argv, **kwargs)
    except (EOFError, KeyboardInterrupt):
        print("\nInput ended or the run was interrupted. Stopped.", file=err)
        return EXIT_FATAL


def _run(argv=None, *, input_fn=input, getpass_fn=getpass.getpass, transport_factory=OdooXmlRpcTransport,
         preflight_fn=version_preflight, out=None, err=None, require_tty=True) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    parser = argparse.ArgumentParser(description="Verify purchase.order field metadata over HTTPS (dry run by default).")
    parser.add_argument("--execute", action="store_true", help="really send the 2 requests (default: dry run, nothing is sent)")
    parser.add_argument("--json-out", metavar="PATH", help="new report file (required with --execute)")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return EXIT_USAGE

    if args.json_out is not None:
        try:
            check_report_destination(args.json_out)
        except ReportError as exc:
            print(str(exc), file=err)
            return EXIT_FATAL
    if not args.execute:
        for line in plan_lines():
            print(line, file=out)
        print("\nDry run: no prompts were shown and nothing was sent.", file=out)
        return EXIT_OK
    if args.json_out is None:
        print("--execute needs --json-out PATH so that the result is saved.", file=err)
        return EXIT_USAGE
    if require_tty and not sys.stdin.isatty():
        print("Run this in an interactive terminal so the API key can be typed with hidden input.", file=err)
        return EXIT_FATAL

    print("First a few details. Nothing is sent and no API key is requested until you confirm the plan.", file=out)
    base_url, problem = parse_https_base_url(_ask("Odoo TEST server address (https:// only): ", input_fn))
    if problem:
        print(f"{problem} Stopped: no API key was requested and nothing was sent.", file=err)
        return EXIT_FATAL
    db = _ask("Odoo database name: ", input_fn)
    login = _ask("Odoo login (sent for authentication): ", input_fn)
    if not db or not login:
        print("The database name and the login are required. Stopped: nothing was sent.", file=err)
        return EXIT_FATAL
    host = urlsplit(base_url).netloc

    print("\n=== Plan (nothing has been sent yet) ===", file=out)
    for line in plan_lines(host):
        print(line, file=out)
    if _ask("\nType YES to continue, anything else cancels: ", input_fn) != "YES":
        print("Cancelled. Nothing was sent.", file=out)
        return EXIT_FATAL
    if _ask("Type TEST to confirm this is the TEST server and not production: ", input_fn) != "TEST":
        print("Not confirmed. Stopped: no API key was requested and nothing was sent.", file=out)
        return EXIT_FATAL

    # Keyless preflight: BEFORE the report file is created and BEFORE the key is requested.
    print("\nChecking the secure connection (keyless version request) ...", file=out)
    try:
        version = preflight_fn(base_url)
    except ProviderError as exc:
        print(f"\nPreflight failed: {exc.code}: {exc.message} Stopped: no API key was requested and nothing "
              "else was sent.", file=err)
        return EXIT_FATAL
    except Exception as exc:  # fixed text only: never print an unexpected message
        print(f"\nPreflight failed: unexpected {type(exc).__name__}. Stopped: no API key was requested.", file=err)
        return EXIT_FATAL
    print("Preflight passed: the address answered over HTTPS with a verified certificate.", file=out)

    report = PendingReport(args.json_out)
    try:
        try:
            report.prepare()
        except ReportError as exc:
            print(f"{exc} Stopped: no API key was requested and nothing was sent.", file=err)
            return EXIT_FATAL
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                secret = getpass_fn("Odoo API key (typing is hidden): ")
            except getpass.GetPassWarning:
                print("Hidden input is not available here; stopping so the key is never echoed.", file=err)
                return EXIT_FATAL
        try:
            transport = transport_factory(base_url, db, login, secret)
            raw = transport.call(MODEL, METHOD, [], {"attributes": list(FIELD_ATTRIBUTES)})
            result = analyse(raw, host, version)
        except (ProviderError, InsecureTransportError) as exc:
            code = getattr(exc, "code", "insecure_transport")
            print(f"\nStopped: {code}: {getattr(exc, 'message', None) or 'The address was refused.'}", file=err)
            return EXIT_FATAL
        except Exception as exc:  # never print an unexpected message: it could contain request details
            print(f"\nStopped: unexpected {type(exc).__name__}.", file=err)
            return EXIT_FATAL
        finally:
            secret = transport = None  # noqa: F841
        render(result, out)
        try:
            report.save(result)
        except ReportError as exc:
            print(f"\nThe results above were NOT saved. {exc}", file=err)
            return EXIT_FATAL
        print(f"\nField metadata saved to {args.json_out} (no key, login or database name).", file=out)
        return exit_code_for(result)
    finally:
        report.discard()


if __name__ == "__main__":
    sys.exit(main())
