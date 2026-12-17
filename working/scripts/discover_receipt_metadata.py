"""Discover the technical fields and relationships of the Odoo receipt models, in particular the field that the Odoo
screen labels "Delay Count". METADATA ONLY.

    python3 -B scripts/discover_receipt_metadata.py --environment test --url https://HOST[:PORT]            (dry run)
    python3 -B scripts/discover_receipt_metadata.py --environment test --url http://192.168.1.4:8080 \\
            --allow-insecure-http --execute --json-out ~/receipt_metadata.json

What it does, and nothing else:
  1. ``common.version()``  keyless, sent BEFORE any credential is asked for.
  2. ``fields_get`` on exactly five models: stock.picking, stock.move, stock.move.line, purchase.order,
     purchase.order.line, with the attributes string, type, readonly, required, relation, store, selection.
No other method exists in this file. No record, chatter message, attachment or user is read.

Safeguards
  * HTTPS is the rule: certificate chain and host name are verified, TLS 1.2 or newer, never switched off.
  * TEMPORARY EXCEPTION (owner-approved because the test server has no HTTPS): plain HTTP is accepted ONLY with the explicit
    flag --allow-insecure-http, ONLY for --environment test, ONLY for exactly http://192.168.1.4:8080, with a prominent
    warning and a second typed confirmation. An https:// address is never downgraded; production never accepts HTTP. The
    exception exists in this script only: nothing in app/ or desktop/ uses or imports it.
  * Credentials in the address, a path, a query, a redirect, a host not approved for the environment: all refused.
  * The certificate chain AND host name are verified (TLS 1.2 or newer). Verification is never switched off.
  * The API key is read with hidden input only (never from arguments, environment variables or files), asked LAST,
    and is never printed, logged or saved. Neither is the user id or the database name.
  * Nothing is sent without an interactive terminal and an explicit typed confirmation (production needs a second one).
  * The report is optional, holds no credential, never overwrites a file, has owner-only permissions and is written
    atomically.
  * It does not touch the application's connector, model allowlist, approved fields, database or settings.

Use a temporary, least-privilege Odoo account and a dedicated API key (never an administrator, never a password) and
revoke the key afterwards. On plain HTTP the database name, user id and key cross the network WITHOUT ENCRYPTION.

Exit codes: 0 finished, 1 stopped or failed, 2 usage error or refused destination.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import getpass
import http.client
import json
import os
import re
import socket
import ssl
import sys
import tempfile
import xmlrpc.client
from typing import Any, Callable
from urllib.parse import urlsplit
from xml.parsers.expat import ExpatError

MODEL = "stock.picking"                      # the model that carries Delay Count
MODELS = ("stock.picking", "stock.move", "stock.move.line", "purchase.order", "purchase.order.line")
METHOD = "fields_get"
ATTRIBUTES = ("string", "type", "readonly", "required", "relation", "store", "selection")
INSECURE_URL = "http://192.168.1.4:8080"    # the one plain-HTTP address that --allow-insecure-http can ever accept
INSECURE_ACK = "I ACCEPT PLAIN HTTP FOR TEST"
COMMON_PATH = "/xmlrpc/2/common"
OBJECT_PATH = "/xmlrpc/2/object"
VERSION_KEYS = ("server_version", "server_version_info", "server_serie", "protocol_version")
TIMEOUT_SECONDS = 30.0
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_UID = 2_147_483_647
ENVIRONMENTS = ("test", "production")
TEST_HOST = "192.168.1.4"          # the one host the test environment may use (same machine as the existing test server)

# Fields a delayed-goods-receipt view would probably need, per model. Only those that really exist in the answer are reported.
RELEVANT_FIELDS = {
    "stock.picking": ("id", "name", "state", "picking_type_id", "picking_type_code", "scheduled_date", "date_deadline", "date_done",
                      "date", "create_date", "write_date", "origin", "partner_id", "location_id", "location_dest_id", "user_id",
                      "purchase_id", "group_id", "return_id", "move_ids", "move_ids_without_package", "move_line_ids",
                      "backorder_id", "company_id", "priority"),
    "stock.move": ("id", "picking_id", "product_id", "product_uom_qty", "quantity", "quantity_done", "product_qty", "product_uom",
                   "state", "purchase_line_id", "origin", "location_id", "location_dest_id", "picking_type_id", "partner_id"),
    "stock.move.line": ("id", "picking_id", "move_id", "product_id", "quantity", "qty_done", "reserved_uom_qty", "product_uom_id",
                        "state", "location_id", "location_dest_id"),
    "purchase.order": ("id", "name", "partner_id", "user_id", "state", "date_order", "date_planned", "picking_ids", "picking_count",
                       "receipt_status", "order_line", "origin", "currency_id"),
    "purchase.order.line": ("id", "order_id", "product_id", "product_qty", "qty_received", "qty_invoiced", "product_uom",
                            "date_planned", "move_ids", "state", "partner_id"),
}
# Relationships worth proving from the metadata itself: (model, field, the model it must point at).
EXPECTED_LINKS = (
    ("stock.picking", "purchase_id", "purchase.order"), ("stock.picking", "partner_id", "res.partner"),
    ("stock.picking", "user_id", "res.users"), ("stock.picking", "picking_type_id", "stock.picking.type"),
    ("stock.picking", "location_dest_id", "stock.location"), ("stock.picking", "move_ids", "stock.move"),
    ("stock.move", "picking_id", "stock.picking"), ("stock.move", "product_id", "product.product"),
    ("stock.move", "product_uom", "uom.uom"), ("stock.move", "purchase_line_id", "purchase.order.line"),
    ("stock.move.line", "picking_id", "stock.picking"), ("stock.move.line", "move_id", "stock.move"),
    ("purchase.order", "picking_ids", "stock.picking"), ("purchase.order", "partner_id", "res.partner"),
    ("purchase.order", "user_id", "res.users"), ("purchase.order.line", "order_id", "purchase.order"),
    ("purchase.order.line", "move_ids", "stock.move"),
)


class DiscoveryError(Exception):
    """Every message is fixed text: it never contains the key, the database, the user id or text sent by the server."""


class RefusedDestination(DiscoveryError):
    pass


# ======================================================================================= destination and transport
def check_destination(environment: str, url: str, allow_insecure_http: bool = False) -> str:
    """Return the canonical base address, or raise RefusedDestination. Runs before anything is typed or sent."""
    if environment not in ENVIRONMENTS:
        raise RefusedDestination("The environment must be exactly 'test' or 'production'.")
    if not isinstance(url, str) or not url or len(url) > 300 or any(ord(c) <= 32 or ord(c) >= 127 for c in url):
        raise RefusedDestination("The address is missing or not valid.")
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise RefusedDestination("The address is not valid.") from None
    if parts.scheme not in ("http", "https") or not host:
        raise RefusedDestination("The address must look like https://host or https://host:port.")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise RefusedDestination("The address must not contain a user name or password.")
    if parts.path not in ("", "/") or parts.query or parts.fragment or ";" in url:
        raise RefusedDestination("The address must be a plain base address with no path, query or fragment.")
    host = host.lower()
    if environment == "test" and host != TEST_HOST:
        raise RefusedDestination("For the test environment only the approved test host is allowed.")
    if environment == "production" and host == TEST_HOST:
        raise RefusedDestination("The test host cannot be used as production. Test and production must not be mixed.")
    if parts.scheme == "http":
        if not allow_insecure_http:
            raise RefusedDestination(
                "Plain HTTP is refused: the API key would cross the network unencrypted. HTTPS is the rule. The only exception "
                "is the explicit flag --allow-insecure-http, for the test server only. There is no automatic fall-back.")
        if environment != "test" or f"http://{host}" + (f":{port}" if port else "") != INSECURE_URL:
            raise RefusedDestination(f"Plain HTTP is allowed only for the test environment at exactly {INSECURE_URL}.")
        return INSECURE_URL
    return f"https://{host}" + (f":{port}" if port else "")


def build_tls_context() -> ssl.SSLContext:
    """Certificate chain AND host name are verified. Nothing in this file turns verification off."""
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


class _VerifyingTransport(xmlrpc.client.SafeTransport):
    """HTTPS only, verifying context, no gzip, one attempt, no redirect (a non-200 answer is an error), capped size."""

    def __init__(self, timeout: float = TIMEOUT_SECONDS, max_bytes: int = MAX_RESPONSE_BYTES):
        super().__init__(context=build_tls_context())
        self.accept_gzip_encoding = False
        self._timeout, self._max = timeout, max_bytes

    def make_connection(self, host):  # type: ignore[override]
        conn = super().make_connection(host)
        conn.timeout = self._timeout
        return conn

    def parse_response(self, response):  # type: ignore[override]
        data = response.read(self._max + 1)
        if len(data) > self._max:
            raise DiscoveryError("The reply was larger than the safety limit and was discarded.")
        parser, unmarshaller = self.getparser()
        parser.feed(data)
        parser.close()
        return unmarshaller.close()


class _PlainTransport(xmlrpc.client.Transport):
    """The temporary plain-HTTP transport. Same limits as the HTTPS one: one attempt, no gzip, no redirect, capped size."""

    def __init__(self, timeout: float = TIMEOUT_SECONDS, max_bytes: int = MAX_RESPONSE_BYTES):
        super().__init__()
        self.accept_gzip_encoding = False
        self._timeout, self._max = timeout, max_bytes

    def make_connection(self, host):  # type: ignore[override]
        conn = super().make_connection(host)
        conn.timeout = self._timeout
        return conn

    parse_response = _VerifyingTransport.parse_response


def default_proxy_factory(endpoint: str) -> Any:
    if endpoint.startswith("https://"):
        return xmlrpc.client.ServerProxy(endpoint, transport=_VerifyingTransport(), allow_none=False)
    if endpoint.startswith(INSECURE_URL + "/"):                                    # exactly the approved test address
        return xmlrpc.client.ServerProxy(endpoint, transport=_PlainTransport(), allow_none=False)
    raise RefusedDestination("This endpoint may not be used.")


class MetadataReader:
    """Holds the key privately. Its only server calls are common.version() and fields_get on stock.picking."""
    __slots__ = ("_base", "_db", "_uid", "_key", "_factory", "_proxies")

    def __init__(self, base: str, proxy_factory: Callable[[str], Any] | None = None):
        if not (base.startswith("https://") or base == INSECURE_URL):
            raise RefusedDestination("Only https:// addresses (or the approved temporary test address) may be used.")
        self._base, self._db, self._uid, self._key = base, None, None, None
        self._factory, self._proxies = proxy_factory or default_proxy_factory, {}

    def __repr__(self) -> str:
        return "MetadataReader(<credentials hidden>)"

    __str__ = __repr__

    def __reduce__(self):  # cannot be pickled or copied together with its key
        raise TypeError("This object cannot be copied.")

    def set_credentials(self, database: str, uid: int, key: str) -> None:
        if not isinstance(database, str) or not database.strip() or len(database) > 128 \
                or any(ord(c) < 32 or ord(c) == 127 for c in database):
            raise DiscoveryError("The database name is missing or not valid.")
        if isinstance(uid, bool) or not isinstance(uid, int) or not 1 <= uid <= MAX_UID:
            raise DiscoveryError("The user id must be a whole number from 1 to 2147483647.")
        if not isinstance(key, str) or not key.strip() or len(key) > 512:
            raise DiscoveryError("The API key is missing or not valid.")
        self._db, self._uid, self._key = database.strip(), uid, key

    def _proxy(self, path: str) -> Any:
        if path not in self._proxies:
            self._proxies[path] = self._factory(self._base + path)
        return self._proxies[path]

    def _call(self, fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except DiscoveryError:
            raise
        except xmlrpc.client.Fault as fault:
            low = str(fault.faultString or "").lower()          # used only to choose a category, never copied
            if "accessdenied" in low or "access denied" in low:
                raise DiscoveryError("Odoo rejected the database, user id or API key (access denied).") from None
            if "accesserror" in low or "not allowed to access" in low:
                raise DiscoveryError("The account is not allowed to read the field definitions of this model.") from None
            if "does not exist" in low or "doesn't exist" in low or "keyerror" in low:
                raise DiscoveryError("The model stock.picking does not exist in this database.") from None
            raise DiscoveryError("Odoo returned an error that this tool does not recognise. Details were withheld.") from None
        except xmlrpc.client.ProtocolError as err:
            if 300 <= int(err.errcode) < 400:
                raise DiscoveryError("The server tried to redirect the request. Redirects are refused.") from None
            raise DiscoveryError(f"The server answered HTTP {err.errcode}. Check the address and port.") from None
        except (ExpatError, xmlrpc.client.ResponseError):
            raise DiscoveryError("The reply was not valid XML-RPC. Check that the address points to Odoo.") from None
        except ssl.SSLCertVerificationError:
            raise DiscoveryError("The certificate was not accepted (untrusted, expired or wrong host name). "
                                 "Nothing was sent after that. Verification is never switched off.") from None
        except ssl.SSLError:
            raise DiscoveryError("The TLS handshake failed. The server may not offer HTTPS on this port.") from None
        except TimeoutError:
            raise DiscoveryError("The request timed out.") from None
        except ConnectionRefusedError:
            raise DiscoveryError("The connection was refused. Is HTTPS enabled at that address and port?") from None
        except socket.gaierror:
            raise DiscoveryError("The host name could not be resolved.") from None
        except http.client.HTTPException:
            raise DiscoveryError("The server sent a malformed HTTP reply.") from None
        except OSError as err:
            raise DiscoveryError(f"A network error occurred ({type(err).__name__}).") from None

    def server_version(self) -> dict[str, Any]:
        result = self._call(lambda: self._proxy(COMMON_PATH).version())
        if not isinstance(result, dict):
            raise DiscoveryError("The version reply had an unexpected shape.")
        return {k: result[k] for k in VERSION_KEYS if k in result}

    def fields_get(self, model: str = MODEL) -> dict[str, dict[str, Any]]:
        if model not in MODELS:
            raise DiscoveryError("This model is not on the fixed list.")
        if self._key is None:
            raise DiscoveryError("Credentials have not been supplied.")
        raw = self._call(lambda: self._proxy(OBJECT_PATH).execute_kw(
            self._db, self._uid, self._key, model, METHOD, [], {"attributes": list(ATTRIBUTES)}))
        if not isinstance(raw, dict) or not raw or not all(isinstance(v, dict) for v in raw.values()):
            raise DiscoveryError("The field definitions reply had an unexpected shape.")
        out: dict[str, dict[str, Any]] = {}
        for name, spec in raw.items():
            sel = spec.get("selection")
            entry: dict[str, Any] = {
                "string": spec.get("string") if isinstance(spec.get("string"), str) else None,
                "type": spec.get("type") if isinstance(spec.get("type"), str) else None,
                "readonly": bool(spec.get("readonly", False)),
                "required": bool(spec.get("required", False)),
                "relation": spec.get("relation") if isinstance(spec.get("relation"), str) else None,
                # "store" is optional in Odoo's answer: when the server does not state it, it stays unknown (None).
                "store": spec["store"] if isinstance(spec.get("store"), bool) else None,
            }
            if isinstance(sel, list):                                              # fixed choice lists (labels of states, types)
                entry["selection"] = [[str(i[0]), str(i[1])] for i in sel if isinstance(i, (list, tuple)) and len(i) == 2][:60]
            out[str(name)] = entry
        return out


# ======================================================================================= analysis
def _norm(text: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def analyse(fields: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """stock.picking: find fields whose LABEL is "Delay Count" (exact) or resembles it. Never guesses when nothing matches."""
    exact, similar = [], []
    for name in sorted(fields):
        n_label, n_name = _norm(fields[name].get("string")), _norm(name)
        item = {"name": name, **fields[name]}
        if n_label == "delaycount":
            exact.append(item)
        elif "delay" in n_label or "delay" in n_name or ("count" in n_label and ("late" in n_label or "resched" in n_label)):
            similar.append(item)
    rel = RELEVANT_FIELDS[MODEL]
    return {
        "delay_count_exact_label_matches": exact,
        "delay_count_similar_candidates": similar,
        "delay_count_found": bool(exact),
        "note": ("No field has the label 'Delay Count'. Nothing was guessed." if not exact else
                 "Fields whose label is exactly 'Delay Count'. Confirm the meaning before approving any field."),
        "relevant_fields_present": {n: fields[n] for n in rel if n in fields},
        "relevant_fields_missing": [n for n in rel if n not in fields],
    }


def analyse_model(model: str, fields: dict[str, dict[str, Any]]) -> dict[str, Any]:
    rel = RELEVANT_FIELDS[model]
    quantity = {n: fields[n] for n in sorted(fields) if ("qty" in n or "quantity" in n) and fields[n].get("type") in
                ("float", "integer", "monetary")}
    return {"relevant_fields_present": {n: fields[n] for n in rel if n in fields},
            "relevant_fields_missing": [n for n in rel if n not in fields], "quantity_candidates": quantity}


def analyse_relationships(per_model: dict[str, dict[str, dict[str, Any]]]) -> dict[str, Any]:
    """Prove each expected link from the metadata only: the field must exist AND point at the expected model."""
    links = []
    for model, field, target in EXPECTED_LINKS:
        spec = per_model.get(model, {}).get(field)
        if model not in per_model:
            status = "model_not_inspected"
        elif spec is None:
            status = "field_missing"
        elif spec.get("relation") == target:
            status = "verified"
        else:
            status = "points_elsewhere"
        links.append({"model": model, "field": field, "expected_target": target, "status": status,
                      "actual_relation": (spec or {}).get("relation")})
    picking = per_model.get(MODEL, {})
    code = picking.get("picking_type_code", {})
    return {
        "links": links,
        "incoming_receipt_identification": {
            "picking_type_code_field_present": "picking_type_code" in picking,
            "picking_type_code_selection": code.get("selection"),
            "note": ("Receipts would be identified by picking_type_code = 'incoming'." if any(
                v[0] == "incoming" for v in code.get("selection") or []) else
                "No 'incoming' choice was found on picking_type_code; the identification of receipts is NOT verified."),
        },
        "picking_state_selection": picking.get("state", {}).get("selection"),
    }


def build_report(environment: str, transport: str, version: dict[str, Any], per_model: dict[str, dict[str, dict[str, Any]]],
                 unavailable: dict[str, str]) -> dict[str, Any]:
    models: dict[str, Any] = {}
    for m in MODELS:
        if m in per_model:
            models[m] = {"status": "ok", "field_count": len(per_model[m]), "analysis": analyse_model(m, per_model[m]),
                         "fields": {n: per_model[m][n] for n in sorted(per_model[m])}}
        else:
            models[m] = {"status": unavailable.get(m, "not_inspected")}
    return {
        "kind": "odoo_receipt_metadata_discovery",
        "method": METHOD,
        "environment": environment,
        "transport": transport,
        "created_utc": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "server_version": version,
        "models": models,
        "delay_count": analyse(per_model[MODEL]) if MODEL in per_model else {"delay_count_found": False,
                                                                           "note": "stock.picking could not be inspected."},
        "relationships": analyse_relationships(per_model),
    }


# ======================================================================================= report file
def check_report_path(path: str) -> str:
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise DiscoveryError("The report path is not valid.")
    full = os.path.abspath(os.path.expanduser(path))
    if os.path.lexists(full):
        raise DiscoveryError("The report file already exists. It is never overwritten; choose a new name.")
    if not os.path.isdir(os.path.dirname(full)):
        raise DiscoveryError("The folder for the report does not exist.")
    return full


def write_report_atomically(path: str, report: dict[str, Any]) -> None:
    """Temp file in the same folder (owner-only), then a hard link to the final name: the link fails if the name exists,
    so an existing file is never replaced, and a reader never sees a half-written report."""
    folder = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".receipt_meta_", suffix=".tmp", dir=folder)
    try:
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2, sort_keys=True, ensure_ascii=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            raise DiscoveryError("The report file already exists. It is never overwritten; choose a new name.") from None
        except OSError:
            raise DiscoveryError("The report could not be saved.") from None
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


# ======================================================================================= command line
def build_parser() -> argparse.ArgumentParser:
    # There is deliberately no argument that could carry a key, password, user id or database name.
    p = argparse.ArgumentParser(prog="discover_receipt_metadata.py", description="Read-only metadata discovery of stock.picking.")
    p.add_argument("--environment", required=True, choices=ENVIRONMENTS, help="The environment you select. No default.")
    p.add_argument("--url", required=True, help="https://host[:port] of the selected Odoo server.")
    p.add_argument("--allow-insecure-http", action="store_true",
                   help="TEMPORARY, test server only: allow plain HTTP at exactly http://192.168.1.4:8080 after a warning and confirmation.")
    p.add_argument("--execute", action="store_true", help="Really contact the server. Without it nothing is sent.")
    p.add_argument("--json-out", default=None, help="Optional new file for the report (never overwritten).")
    return p


def run(argv: list[str], *, input_fn: Callable[[str], str] = input, getpass_fn: Callable[[str], str] = getpass.getpass,
        isatty: Callable[[], bool] | None = None, proxy_factory: Callable[[str], Any] | None = None,
        out=None, err=None) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    isatty = isatty or (lambda: sys.stdin.isatty() and sys.stdout.isatty())

    def say(text: str = "") -> None:
        print(text, file=out)

    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    try:
        base = check_destination(args.environment, args.url, args.allow_insecure_http)   # before anything is typed or sent
        report_path = check_report_path(args.json_out) if args.json_out else None
    except RefusedDestination as exc:
        print(f"REFUSED: {exc}", file=err)
        return 2
    except DiscoveryError as exc:
        print(f"STOPPED: {exc}", file=err)
        return 1

    insecure = base.startswith("http://")
    say(f"Environment : {args.environment}")
    if insecure:
        say("")
        say("!" * 78)
        say("WARNING: PLAIN HTTP. The database name, user id and API key AND all traffic are NOT encrypted and can be read")
        say("by anyone who can capture network traffic between this computer and the server. This is a TEMPORARY, owner-approved")
        say("exception for the test server only. Use a temporary, least-privilege Odoo account and a dedicated API key (not an")
        say("administrator, not a password), and revoke the key afterwards.")
        say("!" * 78)
        say("")
    say(f"Destination : {base}  ({'PLAIN HTTP, NOT ENCRYPTED' if insecure else 'HTTPS, certificate verified'})")
    say(f"Requests    : 1) common.version() without credentials   2) {METHOD} on: {', '.join(MODELS)}")
    say(f"Attributes  : {', '.join(ATTRIBUTES)}")
    say("No record, chatter, attachment or user data is requested. No write method exists in this tool.")
    say(f"Report      : {report_path or 'none (screen only)'}")
    if not args.execute:
        say("DRY RUN: nothing was sent. Add --execute to run it.")
        return 0
    if not isatty():
        print("STOPPED: an interactive terminal is required (the key is typed with hidden input).", file=err)
        return 1

    per_model: dict[str, dict[str, dict[str, Any]]] = {}
    unavailable: dict[str, str] = {}
    first_problem = ""
    try:
        if input_fn("Type YES to send these requests: ").strip() != "YES":
            say("Not confirmed. Nothing was sent.")
            return 1
        if insecure and input_fn(f"Plain HTTP. Type exactly '{INSECURE_ACK}' to continue: ").strip() != INSECURE_ACK:
            say("Not confirmed. Nothing was sent.")
            return 1
        if args.environment == "production" and input_fn("This is PRODUCTION. Type PRODUCTION to continue: ").strip() != "PRODUCTION":
            say("Not confirmed. Nothing was sent.")
            return 1
        reader = MetadataReader(base, proxy_factory)
        version = reader.server_version()                                           # keyless
        say("Server answered" + (f" (version {version.get('server_version')})." if version.get("server_version") else "."))
        database = input_fn("Database name (not shown again, not saved): ").strip()
        uid_text = input_fn("Numeric user id (not shown again, not saved): ").strip()
        if not re.fullmatch(r"[0-9]{1,10}", uid_text):
            raise DiscoveryError("The user id must be a whole number from 1 to 2147483647.")
        reader.set_credentials(database, int(uid_text), "placeholder")           # checks database and user id BEFORE the key
        key = getpass_fn("API key (hidden; use a dedicated read-only key): ")          # asked last
        reader.set_credentials(database, int(uid_text), key)
        for model in MODELS:
            try:
                per_model[model] = reader.fields_get(model)
            except DiscoveryError as exc:
                text = str(exc)
                first_problem = first_problem or text
                if "not allowed" in text:                                           # missing permission or model: record it, go on
                    unavailable[model] = "access_denied"
                elif "does not exist" in text:
                    unavailable[model] = "model_missing"
                else:
                    raise
                continue
        if not per_model:
            raise DiscoveryError(first_problem or "No model could be inspected with this account.")
        report = build_report(args.environment, "http (unencrypted, explicitly allowed)" if insecure else "https, certificate verified",
                              version, per_model, unavailable)
        if report_path:
            write_report_atomically(report_path, report)
    except DiscoveryError as exc:
        print(f"STOPPED: {exc}", file=err)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("STOPPED: input was cancelled. Nothing further was sent.", file=err)
        return 1

    for m in MODELS:
        say(f"{m}: " + (f"{report['models'][m]['field_count']} fields described." if m in per_model else report["models"][m]["status"]))
    a = report["delay_count"]
    if a.get("delay_count_exact_label_matches"):
        for f in a["delay_count_exact_label_matches"]:
            say(f"  DELAY COUNT FOUND: technical name = {f['name']}  type={f['type']}  readonly={f['readonly']}  "
                f"required={f['required']}  stored={'unknown' if f['store'] is None else f['store']}")
    else:
        say("  No field is labelled 'Delay Count'. Nothing was guessed.")
    for f in a.get("delay_count_similar_candidates", []):
        say(f"  similar lead: {f['name']} ('{f['string']}', {f['type']}) - a lead only, not approved")
    for link in report["relationships"]["links"]:
        say(f"  link {link['model']}.{link['field']} -> {link['expected_target']}: {link['status']}")
    say("  " + report["relationships"]["incoming_receipt_identification"]["note"])
    if report_path:
        say(f"Report saved (owner-only): {report_path}")
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
