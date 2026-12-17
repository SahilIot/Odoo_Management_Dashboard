"""Tests for scripts/discover_receipt_metadata.py (stock.picking metadata discovery, HTTPS only, fields_get only).

MOCKED only: every server is a fake, no socket is opened, nothing contacts Odoo."""
import ast
import importlib.util
import io
import json
import os
import ssl
import stat
import xmlrpc.client
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "discover_receipt_metadata.py"
spec = importlib.util.spec_from_file_location("discover_receipt_metadata_under_test", SCRIPT)
drm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drm)

KEY, DB, UID = "KEY-SECRET-98765", "db_secret_name", "987654"
URL = "https://192.168.1.4:8443"
VERSION = {"server_version": "17.0+e", "server_serie": "17.0", "protocol_version": 1, "extra": "dropped"}


def spec_(string, typ="char", **kw):
    return {"string": string, "type": typ, "readonly": kw.get("readonly", False), "required": kw.get("required", False),
            **({"relation": kw["relation"]} if "relation" in kw else {}), **({"store": kw["store"]} if "store" in kw else {})}


FIELDS = {
    "id": spec_("ID", "integer", readonly=True, store=True),
    "name": spec_("Reference", required=True, store=True),
    "state": spec_("Status", "selection", store=True),
    "scheduled_date": spec_("Scheduled Date", "datetime", store=True),
    "x_studio_delay_count": spec_("Delay Count", "integer", readonly=True, store=True),
    "x_delay_note": spec_("Delay note", store=True),
    "partner_id": spec_("Receive From", "many2one", relation="res.partner", store=True),
    "origin": spec_("Source Document", store=True),
    "purchase_id": spec_("Purchase Order", "many2one", relation="purchase.order", store=False),
}


class FakeServer:
    """Records every call. Only version and execute_kw exist; anything else raises AttributeError."""
    def __init__(self, fields=None, version=VERSION, fault=None, execute_error=None, by_model=None):
        self.calls, self.fields, self.version_value, self.fault, self.execute_error = [], FIELDS if fields is None else fields, version, fault, execute_error
        self.endpoints, self.by_model = [], by_model or {}

    def factory(self, endpoint):
        self.endpoints.append(endpoint)
        outer = self

        class P:
            def version(self):
                outer.calls.append(("version",))
                return outer.version_value

            def execute_kw(self, db, uid, key, model, method, args, kwargs):
                outer.calls.append(("execute_kw", db, uid, key, model, method, args, kwargs))
                if outer.fault:
                    raise xmlrpc.client.Fault(1, outer.fault)
                if outer.execute_error:
                    raise outer.execute_error
                if model in outer.by_model:
                    result = outer.by_model[model]
                    if isinstance(result, Exception):
                        raise result
                    return result
                return outer.fields
        return P()


class Term:
    """Scripted terminal: the answers to the prompts, in order; getpass is a separate hidden channel."""
    def __init__(self, answers=("YES", DB, UID), key=KEY, tty=True):
        self.answers, self.key, self.tty, self.prompts, self.hidden = list(answers), key, tty, [], []

    def input(self, prompt):
        self.prompts.append(prompt)
        return self.answers.pop(0)

    def getpass(self, prompt):
        self.hidden.append(prompt)
        return self.key


HTTP = "http://192.168.1.4:8080"
ACK = "I ACCEPT PLAIN HTTP FOR TEST"


def go(tmp_path, argv, term=None, server=None):
    term, server = term or Term(), server or FakeServer()
    out, err = io.StringIO(), io.StringIO()
    code = drm.run(argv, input_fn=term.input, getpass_fn=term.getpass, isatty=lambda: term.tty,
                   proxy_factory=server.factory, out=out, err=err)
    return code, out.getvalue(), err.getvalue(), term, server


def base(*extra, env="test", url=URL):
    return ["--environment", env, "--url", url, *extra]


# ======================================================================================= HTTPS only
@pytest.mark.parametrize("url", ["http://192.168.1.4:8080", "http://192.168.1.4", "HTTP://192.168.1.4:8080", "ftp://192.168.1.4",
                                 "192.168.1.4:8443", "//192.168.1.4", "", "https://"])
def test_plain_http_and_malformed_addresses_are_refused_before_anything_is_asked_or_sent(tmp_path, url):
    code, out, err, term, server = go(tmp_path, base("--execute", url=url))
    assert code == 2 and "REFUSED" in err
    assert term.prompts == [] and term.hidden == [] and server.calls == [] and server.endpoints == []


def test_the_plain_http_refusal_explains_that_https_must_be_enabled_and_never_falls_back(tmp_path):
    code, out, err, term, server = go(tmp_path, base("--execute", url="http://192.168.1.4:8080"))
    assert "--allow-insecure-http" in err and "no automatic fall-back" in err.lower() and server.endpoints == []


@pytest.mark.parametrize("url", ["https://user:pw@192.168.1.4", "https://192.168.1.4/odoo", "https://192.168.1.4/?a=1",
                                 "https://192.168.1.4#x", "https://192.168.1.4;x", "https://192.168.1.4:99999", "https://a b",
                                 "https://192.168.1.4@evil.example"])
def test_credentials_paths_queries_and_odd_addresses_are_refused(tmp_path, url):
    code, _, err, term, server = go(tmp_path, base("--execute", url=url))
    assert code == 2 and server.calls == [] and term.prompts == []


def test_plain_http_needs_the_explicit_flag_and_only_the_one_approved_address(tmp_path):
    assert drm.check_destination("test", HTTP, True) == HTTP
    assert drm.check_destination("test", HTTP + "/", True) == HTTP
    for url, env in ((HTTP, "production"), ("http://192.168.1.4:8069", "test"), ("http://192.168.1.4", "test"), ("http://192.168.1.5:8080", "test"),
                     ("http://odoo.example.com:8080", "production"), ("http://localhost:8080", "test"), ("http://192.168.1.4:8080/web", "test"),
                     ("http://u:p@192.168.1.4:8080", "test")):
        with pytest.raises(drm.RefusedDestination):
            drm.check_destination(env, url, True)
    with pytest.raises(drm.RefusedDestination):
        drm.check_destination("test", HTTP, False)
    with pytest.raises(drm.RefusedDestination):
        drm.check_destination("test", HTTP)                                                # the flag defaults to off


def test_the_flag_never_downgrades_https_and_https_stays_verified(tmp_path):
    assert drm.check_destination("test", "https://192.168.1.4:8443", True) == "https://192.168.1.4:8443"
    assert drm.default_proxy_factory("https://192.168.1.4:8443/xmlrpc/2/common") is not None
    code, out, *_ = go(tmp_path, base("--allow-insecure-http", url="https://192.168.1.4:8443"))
    assert code == 0 and "HTTPS, certificate verified" in out and "WARNING" not in out
    with pytest.raises(drm.RefusedDestination):
        drm.default_proxy_factory("http://192.168.1.4:8069/xmlrpc/2/common")
    with pytest.raises(drm.RefusedDestination):
        drm.default_proxy_factory("http://10.0.0.1:8080/xmlrpc/2/common")


def test_http_without_the_flag_is_refused_before_anything_is_asked_even_with_execute(tmp_path):
    code, _, err, term, server = go(tmp_path, base("--execute", url=HTTP))
    assert code == 2 and "REFUSED" in err and term.prompts == [] and term.hidden == [] and server.endpoints == []


def test_the_http_dry_run_shows_a_prominent_warning_and_sends_nothing(tmp_path):
    code, out, err, term, server = go(tmp_path, base("--allow-insecure-http", url=HTTP))
    assert code == 0 and "WARNING: PLAIN HTTP" in out and "NOT encrypted" in out and "least-privilege" in out and "!!!!" in out
    assert "revoke the key" in out and "DRY RUN" in out and server.calls == [] and term.prompts == []


def test_http_needs_a_second_exact_confirmation_before_anything_is_sent(tmp_path):
    argv = base("--allow-insecure-http", "--execute", url=HTTP)
    for answer in ("yes", "", "I ACCEPT", "YES"):
        code, out, _, term, server = go(tmp_path, argv, term=Term(answers=["YES", answer]))
        assert code == 1 and "Not confirmed" in out and server.calls == [] and server.endpoints == [] and term.hidden == []
    code, out, _, term, server = go(tmp_path, argv, term=Term(answers=["YES", ACK, DB, UID]))
    assert code == 0 and term.prompts[1].startswith("Plain HTTP. Type exactly") and len(term.hidden) == 1
    assert server.endpoints[0].startswith(HTTP + "/")
    assert "NOT encrypted" in out and "PLAIN HTTP" in out


def test_the_plain_transport_has_the_same_limits_and_the_exception_stays_inside_the_script():
    t = drm._PlainTransport()
    assert t.accept_gzip_encoding is False and t._max == drm.MAX_RESPONSE_BYTES and t._timeout == drm.TIMEOUT_SECONDS
    assert drm.default_proxy_factory(HTTP + "/xmlrpc/2/common") is not None
    for path in ("app", "desktop"):
        for f in (ROOT / path).rglob("*.py"):
            assert "allow_insecure_http" not in f.read_text() and "INSECURE" not in f.read_text(), f
    import re as _re
    assert drm.TIMEOUT_SECONDS <= 30 and _re.search(r"http://", SCRIPT.read_text()).group()


def test_the_test_environment_accepts_only_the_approved_test_host(tmp_path):
    assert drm.check_destination("test", "https://192.168.1.4:8443") == "https://192.168.1.4:8443"
    assert drm.check_destination("test", "https://192.168.1.4") == "https://192.168.1.4"
    for url in ("https://odoo.example.com", "https://192.168.1.5", "https://localhost"):
        with pytest.raises(drm.RefusedDestination):
            drm.check_destination("test", url)


def test_production_needs_https_a_selected_environment_and_never_the_test_host(tmp_path):
    assert drm.check_destination("production", "https://Odoo.Example.com") == "https://odoo.example.com"
    with pytest.raises(drm.RefusedDestination):
        drm.check_destination("production", "https://192.168.1.4")
    with pytest.raises(drm.RefusedDestination):
        drm.check_destination("production", "http://odoo.example.com")
    with pytest.raises(drm.RefusedDestination):
        drm.check_destination("staging", URL)
    code, *_ = go(tmp_path, ["--url", URL, "--execute"])                       # no environment selected: usage error
    assert code == 2


def test_the_default_transport_is_https_with_certificate_and_host_name_verification():
    ctx = drm.build_tls_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is True and ctx.minimum_version >= ssl.TLSVersion.TLSv1_2
    t = drm._VerifyingTransport()
    assert t.accept_gzip_encoding is False and t.context.verify_mode == ssl.CERT_REQUIRED and t.context.check_hostname
    with pytest.raises(drm.RefusedDestination):
        drm.default_proxy_factory("http://192.168.1.4/xmlrpc/2/common")
    assert drm.default_proxy_factory("https://192.168.1.4/xmlrpc/2/common") is not None
    with pytest.raises(drm.RefusedDestination):
        drm.MetadataReader("http://192.168.1.4")


def test_nothing_in_the_script_switches_verification_off_or_follows_redirects():
    src = SCRIPT.read_text().lower()
    for bad in ("cert_none", "check_hostname = false", "check_hostname=false", "verify=false", "_create_unverified_context",
                "_create_default_https_context", "unverified"):
        assert bad not in src
    assert "urlopen" not in src and "import requests" not in src and "httpx" not in src


def test_a_certificate_failure_stops_before_the_key_is_asked_and_says_verification_stays_on(tmp_path):
    class Bad:
        def factory(self, endpoint):
            class P:
                def version(self):
                    raise ssl.SSLCertVerificationError("secret-detail 192.168.1.4")
            return P()
    term = Term()
    out, err = io.StringIO(), io.StringIO()
    code = drm.run(base("--execute"), input_fn=term.input, getpass_fn=term.getpass, isatty=lambda: True,
                   proxy_factory=Bad().factory, out=out, err=err)
    assert code == 1 and "certificate was not accepted" in err.getvalue() and "secret-detail" not in err.getvalue()
    assert term.hidden == [] and term.prompts == ["Type YES to send these requests: "]    # no key, no database, no user id asked


def test_a_redirect_answer_is_refused(tmp_path):
    server = FakeServer()
    class P:
        def version(self):
            raise xmlrpc.client.ProtocolError("https://x", 302, "Found", {})
    code, _, err, term, _ = go(tmp_path, base("--execute"), server=type("S", (), {"factory": lambda self, e: P(), "calls": []})())
    assert code == 1 and "redirect" in err.lower() and term.hidden == []


# ======================================================================================= credentials and confirmation
def test_there_is_no_argument_that_could_carry_a_key_or_a_user_id():
    actions = {a.dest for a in drm.build_parser()._actions}
    assert actions == {"help", "environment", "url", "allow_insecure_http", "execute", "json_out"}
    for forbidden in ("--key", "--api-key", "--password", "--token", "--uid", "--db", "--login"):
        with pytest.raises(SystemExit):
            drm.build_parser().parse_args(base() + [forbidden, "x"])
    src = SCRIPT.read_text()
    assert "os.environ" not in src and "getenv" not in src and "sys.argv[" not in src.replace("sys.argv[1:]", "")


def test_the_key_is_read_with_hidden_input_only_and_last(tmp_path):
    code, out, err, term, server = go(tmp_path, base("--execute"))
    assert code == 0 and len(term.hidden) == 1 and "hidden" in term.hidden[0]
    assert all("key" not in p.lower() for p in term.prompts)                  # the key is never asked through visible input
    assert term.prompts == ["Type YES to send these requests: ", "Database name (not shown again, not saved): ",
                            "Numeric user id (not shown again, not saved): "]
    assert [c[0] for c in server.calls] == ["version"] + ["execute_kw"] * 5     # version first, keyless
    assert server.calls[0] == ("version",) and all(c[3] == KEY for c in server.calls[1:])


def test_a_dry_run_sends_and_asks_nothing(tmp_path):
    code, out, err, term, server = go(tmp_path, base())
    assert code == 0 and "DRY RUN" in out and server.calls == [] and server.endpoints == [] and term.prompts == []


def test_nothing_is_sent_without_the_exact_confirmation(tmp_path):
    for answer in ("yes", "y", "", "YES please"):
        code, out, _, term, server = go(tmp_path, base("--execute"), term=Term(answers=[answer]))
        assert code == 1 and "Nothing was sent" in out and server.calls == [] and term.hidden == []


def test_nothing_is_sent_without_an_interactive_terminal(tmp_path):
    code, _, err, term, server = go(tmp_path, base("--execute"), term=Term(tty=False))
    assert code == 1 and "interactive terminal" in err and server.calls == [] and term.prompts == []


def test_production_needs_a_second_typed_confirmation(tmp_path):
    prod = base("--execute", env="production", url="https://odoo.example.com")
    code, out, _, term, server = go(tmp_path, prod, term=Term(answers=["YES", "no"]))
    assert code == 1 and server.calls == [] and term.hidden == []
    code, *_rest = go(tmp_path, prod, term=Term(answers=["YES", "PRODUCTION", DB, UID]))
    assert code == 0 and _rest[2].prompts[1].startswith("This is PRODUCTION")


@pytest.mark.parametrize("uid", ["", "abc", "0", "-1", "1.5", "99999999999", "True"])
def test_a_bad_user_id_stops_before_the_key_is_asked(tmp_path, uid):
    code, _, err, term, server = go(tmp_path, base("--execute"), term=Term(answers=["YES", DB, uid]))
    assert code == 1 and term.hidden == [] and [c[0] for c in server.calls] == ["version"]


def test_credentials_never_appear_in_output_errors_or_representations(tmp_path):
    report = tmp_path / "r.json"
    code, out, err, term, server = go(tmp_path, base("--execute", "--json-out", str(report)))
    for text in (out, err, report.read_text(), repr(drm.MetadataReader("https://h")), str(drm.MetadataReader("https://h"))):
        assert KEY not in text and DB not in text and UID not in text
    r = drm.MetadataReader("https://h")
    r.set_credentials(DB, 5, KEY)
    assert KEY not in repr(r) and "hidden" in repr(r)
    with pytest.raises(TypeError):
        import pickle
        pickle.dumps(r)
    fail = FakeServer(fault="AccessDenied: key KEY-SECRET-98765 db db_secret_name")
    code, out, err, *_ = go(tmp_path, base("--execute"), server=fail)
    assert code == 1 and KEY not in err + out and DB not in err + out and "access denied" in err.lower()


# ======================================================================================= only fields_get on stock.picking
def test_the_only_object_calls_are_fields_get_on_the_five_fixed_models_with_the_fixed_attributes(tmp_path):
    code, _, _, _, server = go(tmp_path, base("--execute"))
    execs = [c for c in server.calls if c[0] == "execute_kw"]
    assert [c[4] for c in execs] == ["stock.picking", "stock.move", "stock.move.line", "purchase.order", "purchase.order.line"]
    for _, db, uid, key, model, method, args, kwargs in execs:
        assert (method, args) == ("fields_get", [])
        assert kwargs == {"attributes": ["string", "type", "readonly", "required", "relation", "store", "selection"]}
        assert db == DB and uid == int(UID) and key == KEY
    assert server.endpoints == ["https://192.168.1.4:8443/xmlrpc/2/common", "https://192.168.1.4:8443/xmlrpc/2/object"]


def test_the_script_contains_no_record_level_or_write_method_and_no_other_model():
    tree = ast.parse(SCRIPT.read_text())
    strings = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    banned = {"search", "search_read", "read", "search_count", "read_group", "create", "write", "unlink", "copy", "name_search",
              "button_validate", "action_confirm", "action_done", "authenticate", "check_access_rights", "call_kw", "execute"}
    assert not (strings & banned)
    calls = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert not (calls & (banned - {"read", "write", "unlink"}))                            # read: HTTP reply; write and unlink: our own report and temp file only
    assert drm.MODEL == "stock.picking" and drm.METHOD == "fields_get"
    for model in ("mail.message", "mail.activity", "mail.followers", "ir.attachment", "hr.employee"):
        assert model not in strings
    assert "res.users" not in drm.MODELS and "res.partner" not in drm.MODELS            # they appear only as expected link targets
    assert drm.MODELS == ("stock.picking", "stock.move", "stock.move.line", "purchase.order", "purchase.order.line")
    with pytest.raises(drm.DiscoveryError):
        r = drm.MetadataReader("https://h", FakeServer().factory)
        r.set_credentials(DB, 3, KEY)
        r.fields_get("res.partner")
    reader_methods = {m for m in vars(drm.MetadataReader) if not m.startswith("_")}
    assert reader_methods == {"set_credentials", "server_version", "fields_get"}


# ======================================================================================= Delay Count discovery
def test_a_field_labelled_delay_count_is_identified_with_its_exact_technical_name(tmp_path):
    code, out, _, _, _ = go(tmp_path, base("--execute"))
    assert code == 0 and "DELAY COUNT FOUND: technical name = x_studio_delay_count" in out
    assert "type=integer" in out and "readonly=True" in out and "stored=True" in out
    a = drm.analyse({k: {**v, "relation": v.get("relation"), "store": v.get("store")} for k, v in FIELDS.items()})
    assert [f["name"] for f in a["delay_count_exact_label_matches"]] == ["x_studio_delay_count"] and a["delay_count_found"] is True
    assert [f["name"] for f in a["delay_count_similar_candidates"]] == ["x_delay_note"]                    # only a lead


def test_the_label_match_ignores_case_spacing_and_punctuation_but_never_the_technical_name():
    fields = {"a": spec_("delay  COUNT"), "b": spec_("Delay-Count"), "delay_count": spec_("Something else"), "c": spec_("Count")}
    names = [f["name"] for f in drm.analyse(fields)["delay_count_exact_label_matches"]]
    assert names == ["a", "b"]
    assert [f["name"] for f in drm.analyse(fields)["delay_count_similar_candidates"]] == ["delay_count"]


def test_missing_delay_count_metadata_is_reported_and_nothing_is_guessed(tmp_path):
    fields = {k: v for k, v in FIELDS.items() if "delay" not in k}
    report = tmp_path / "r.json"
    code, out, _, _, _ = go(tmp_path, base("--execute", "--json-out", str(report)), server=FakeServer(fields=fields))
    data = json.loads(report.read_text())
    assert code == 0 and "No field is labelled 'Delay Count'. Nothing was guessed." in out and "FOUND" not in out
    a = data["delay_count"]
    assert a["delay_count_found"] is False and a["delay_count_exact_label_matches"] == [] and a["delay_count_similar_candidates"] == []
    assert "Nothing was guessed" in a["note"]


def test_the_store_attribute_is_unknown_when_the_server_does_not_state_it():
    server = FakeServer(fields={"x": {"string": "Delay Count", "type": "integer", "readonly": True, "required": False}})
    r = drm.MetadataReader("https://h", server.factory)
    r.set_credentials(DB, 3, KEY)
    assert r.fields_get()["x"] == {"string": "Delay Count", "type": "integer", "readonly": True, "required": False,
                                   "relation": None, "store": None}


def test_the_report_has_the_full_metadata_for_every_model_the_environment_and_the_version(tmp_path):
    report = tmp_path / "r.json"
    go(tmp_path, base("--execute", "--json-out", str(report)))
    data = json.loads(report.read_text())
    assert data["method"] == "fields_get" and data["environment"] == "test" and data["transport"] == "https, certificate verified"
    assert data["server_version"] == {"server_version": "17.0+e", "server_serie": "17.0", "protocol_version": 1}
    assert set(data["models"]) == set(drm.MODELS) and all(m["status"] == "ok" for m in data["models"].values())
    pick = data["models"]["stock.picking"]
    assert pick["field_count"] == len(FIELDS) and set(pick["fields"]) == set(FIELDS)
    assert pick["fields"]["partner_id"]["relation"] == "res.partner" and pick["fields"]["purchase_id"]["store"] is False
    assert {"name", "state", "scheduled_date", "origin", "partner_id", "purchase_id"} <= set(pick["analysis"]["relevant_fields_present"])
    assert "date_done" in pick["analysis"]["relevant_fields_missing"] and "state" not in pick["analysis"]["relevant_fields_missing"]
    assert data["delay_count"]["delay_count_exact_label_matches"][0]["name"] == "x_studio_delay_count"


def test_a_plain_http_run_is_labelled_as_such_in_the_report_without_any_credential(tmp_path):
    report = tmp_path / "r.json"
    code, *_ = go(tmp_path, base("--allow-insecure-http", "--execute", "--json-out", str(report), url=HTTP),
                  term=Term(answers=["YES", ACK, DB, UID]))
    text = report.read_text()
    assert code == 0 and json.loads(text)["transport"] == "http (unencrypted, explicitly allowed)"
    assert KEY not in text and DB not in text and "192.168.1.4" not in text and "8080" not in text


MOVE = {"id": spec_("ID", "integer"), "picking_id": spec_("Transfer", "many2one", relation="stock.picking"),
        "product_id": spec_("Product", "many2one", relation="product.product"), "product_uom_qty": spec_("Demand", "float"),
        "quantity": spec_("Quantity", "float"), "product_uom": spec_("UoM", "many2one", relation="uom.uom"),
        "purchase_line_id": spec_("Purchase Order Line", "many2one", relation="purchase.order.line"), "note": spec_("Note")}
PO = {"name": spec_("Order Reference"), "partner_id": spec_("Vendor", "many2one", relation="res.partner"),
      "user_id": spec_("Buyer", "many2one", relation="res.users"), "picking_ids": spec_("Receptions", "one2many", relation="stock.picking")}
POL = {"order_id": spec_("Order", "many2one", relation="purchase.order"), "product_qty": spec_("Quantity", "float"),
       "qty_received": spec_("Received Qty", "float"), "move_ids": spec_("Stock Moves", "one2many", relation="stock.move")}


def full_server(**kw):
    picking = {**FIELDS, "picking_type_code": {**spec_("Type of Operation", "selection"),
                                               "selection": [["incoming", "Receipt"], ["outgoing", "Delivery"], ["internal", "Internal Transfer"]]},
               "picking_type_id": spec_("Operation Type", "many2one", relation="stock.picking.type"),
               "state": {**spec_("Status", "selection"), "selection": [["draft", "Draft"], ["assigned", "Ready"], ["done", "Done"]]},
               "partner_id": spec_("Receive From", "many2one", relation="res.partner"),
               "purchase_id": spec_("Purchase Order", "many2one", relation="purchase.order"),
               "user_id": spec_("Responsible", "many2one", relation="res.users"),
               "location_dest_id": spec_("Destination Location", "many2one", relation="stock.location"),
               "move_ids": spec_("Stock Moves", "one2many", relation="stock.move")}
    return FakeServer(by_model={"stock.picking": picking, "stock.move": MOVE, "stock.move.line": {"id": spec_("ID", "integer")},
                                "purchase.order": PO, "purchase.order.line": POL}, **kw)


def test_relationships_are_proven_from_the_metadata_and_receipts_are_identified_by_the_operation_type(tmp_path):
    report = tmp_path / "r.json"
    go(tmp_path, base("--execute", "--json-out", str(report)), server=full_server())
    rel = json.loads(report.read_text())["relationships"]
    status = {(l["model"], l["field"]): l["status"] for l in rel["links"]}
    assert status[("stock.picking", "purchase_id")] == "verified" and status[("stock.move", "purchase_line_id")] == "verified"
    assert status[("purchase.order", "picking_ids")] == "verified" and status[("purchase.order.line", "order_id")] == "verified"
    assert status[("stock.move.line", "move_id")] == "field_missing"                           # not guessed
    assert rel["incoming_receipt_identification"]["picking_type_code_field_present"] is True
    assert ["incoming", "Receipt"] in rel["incoming_receipt_identification"]["picking_type_code_selection"]
    assert "picking_type_code = 'incoming'" in rel["incoming_receipt_identification"]["note"]
    assert ["assigned", "Ready"] in rel["picking_state_selection"]


def test_a_relation_pointing_at_the_wrong_model_is_flagged_and_missing_identification_is_not_assumed():
    per = {"stock.picking": {"purchase_id": spec_("PO", "many2one", relation="sale.order")}, "stock.move": {}}
    rel = drm.analyse_relationships(per)
    st = {(l["model"], l["field"]): l["status"] for l in rel["links"]}
    assert st[("stock.picking", "purchase_id")] == "points_elsewhere" and st[("stock.move", "picking_id")] == "field_missing"
    assert st[("purchase.order", "name")] if False else st[("purchase.order", "picking_ids")] == "model_not_inspected"
    assert "NOT verified" in rel["incoming_receipt_identification"]["note"]


def test_quantity_fields_are_listed_from_the_metadata_by_type_for_each_model(tmp_path):
    report = tmp_path / "r.json"
    go(tmp_path, base("--execute", "--json-out", str(report)), server=full_server())
    models = json.loads(report.read_text())["models"]
    assert set(models["stock.move"]["analysis"]["quantity_candidates"]) == {"product_uom_qty", "quantity"}
    assert set(models["purchase.order.line"]["analysis"]["quantity_candidates"]) == {"product_qty", "qty_received"}
    assert "note" not in models["stock.move"]["analysis"]["quantity_candidates"]


def test_a_model_the_account_cannot_use_is_reported_and_the_others_continue(tmp_path):
    report = tmp_path / "r.json"
    server = full_server()
    server.by_model["stock.move.line"] = xmlrpc.client.Fault(1, "AccessError: not allowed to access stock.move.line")
    server.by_model["purchase.order.line"] = xmlrpc.client.Fault(1, "KeyError: 'purchase.order.line'")
    code, out, *_ = go(tmp_path, base("--execute", "--json-out", str(report)), server=server)
    models = json.loads(report.read_text())["models"]
    assert code == 0 and models["stock.move.line"]["status"] == "access_denied" and models["purchase.order.line"]["status"] == "model_missing"
    assert models["stock.picking"]["status"] == "ok" and "access_denied" in out


def test_an_unexpected_field_type_for_the_label_is_still_reported_with_its_real_type():
    a = drm.analyse({"x": spec_("Delay Count", "char"), "y": spec_("Delay Count", "float")})
    assert [(f["name"], f["type"]) for f in a["delay_count_exact_label_matches"]] == [("x", "char"), ("y", "float")]


# ======================================================================================= the report file
def test_an_existing_report_is_never_overwritten_and_is_found_before_the_key_is_asked(tmp_path):
    report = tmp_path / "r.json"
    report.write_text("PRECIOUS")
    code, _, err, term, server = go(tmp_path, base("--execute", "--json-out", str(report)))
    assert code == 1 and "already exists" in err and report.read_text() == "PRECIOUS"
    assert term.prompts == [] and term.hidden == [] and server.calls == []


def test_a_report_that_appears_during_the_run_is_still_not_overwritten(tmp_path):
    report = tmp_path / "r.json"
    class Racing(FakeServer):
        def factory(self, endpoint):
            p = super().factory(endpoint)
            orig = p.execute_kw
            def racing(*a, **k):
                report.write_text("RACE")
                return orig(*a, **k)
            p.execute_kw = racing
            return p
    code, _, err, *_ = go(tmp_path, base("--execute", "--json-out", str(report)), server=Racing())
    assert code == 1 and report.read_text() == "RACE" and "already exists" in err
    assert [p.name for p in tmp_path.iterdir()] == ["r.json"]                  # no temp file left behind


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_the_report_is_owner_only_and_written_atomically_with_no_temp_file_left(tmp_path):
    report = tmp_path / "r.json"
    go(tmp_path, base("--execute", "--json-out", str(report)))
    assert stat.S_IMODE(report.stat().st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["r.json"]
    json.loads(report.read_text())


def test_a_missing_report_folder_is_refused_before_anything_is_sent(tmp_path):
    code, _, err, term, server = go(tmp_path, base("--execute", "--json-out", str(tmp_path / "nope" / "r.json")))
    assert code == 1 and "folder" in err and server.calls == [] and term.prompts == []


def test_a_hard_error_in_the_middle_stops_the_run_and_writes_no_report(tmp_path):
    report = tmp_path / "r.json"
    server = full_server()
    server.by_model["stock.move"] = xmlrpc.client.Fault(1, "odoo.exceptions.UserError secret-detail")
    code, _, err, _, srv = go(tmp_path, base("--execute", "--json-out", str(report)), server=server)
    assert code == 1 and not report.exists() and "secret-detail" not in err
    assert [c[4] for c in srv.calls if c[0] == "execute_kw"] == ["stock.picking", "stock.move"]           # nothing asked after the failure


def test_no_report_is_written_when_the_run_fails(tmp_path):
    report = tmp_path / "r.json"
    code, *_ = go(tmp_path, base("--execute", "--json-out", str(report)), server=FakeServer(fault="AccessError: not allowed to access"))
    assert code == 1 and not report.exists() and list(tmp_path.iterdir()) == []


# ======================================================================================= error handling
@pytest.mark.parametrize("fault, expect", [("AccessError: not allowed to access stock.picking", "not allowed to read"),
                                           ("KeyError: 'stock.picking'", "does not exist"),
                                           ("odoo.exceptions.UserError secret-text-xyz", "not recognise")])
def test_server_errors_are_mapped_to_fixed_messages_that_never_copy_server_text(tmp_path, fault, expect):
    code, out, err, *_ = go(tmp_path, base("--execute"), server=FakeServer(fault=fault))
    assert code == 1 and expect in err and "secret-text-xyz" not in err + out


@pytest.mark.parametrize("reply", [[], {}, {"a": 1}, "text"])
def test_unexpected_replies_are_rejected(tmp_path, reply):
    code, _, err, *_ = go(tmp_path, base("--execute"), server=FakeServer(fields=reply))
    assert code == 1 and "unexpected shape" in err


def test_cancelling_input_stops_cleanly(tmp_path):
    class T(Term):
        def input(self, prompt):
            raise KeyboardInterrupt
    code, _, err, *_ = go(tmp_path, base("--execute"), term=T())
    assert code == 1 and "cancelled" in err


# ======================================================================================= nothing existing changes
def test_the_application_allowlists_are_untouched_by_this_script():
    from app.odoo import xmlrpc_connector as xc
    from app.sync import approved_fields as af
    assert "stock.picking" not in xc.APPROVED_MODELS and "stock.picking" not in af.ALLOWED_MODELS
    assert af.APPROVED_FIELDS["purchase.order"] == af.PURCHASE_ORDER_APPROVED_FIELDS and len(af.PURCHASE_ORDER_APPROVED_FIELDS) == 10
    assert all(af.APPROVED_FIELDS[m] == () for m in af.ALLOWED_MODELS if m != "purchase.order")
    for path in ("app", "desktop"):
        for f in (ROOT / path).rglob("*.py"):
            assert "discover_receipt_metadata" not in f.read_text(), f
    src = SCRIPT.read_text()
    assert "from app" not in src and "import app" not in src
