"""Tests for scripts/verify_purchase_metadata.py. STATIC and MOCKED only: no socket is ever opened
(tests/conftest.py blocks the network). Nothing here contacts Odoo."""
import importlib.util
import io
import os
import re
import stat
from pathlib import Path

import pytest

from app.sync.provider import ProviderError
from app.sync.rpc_transport import OdooXmlRpcTransport, mark_as_test_double

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "verify_purchase_metadata.py"
spec = importlib.util.spec_from_file_location("verify_purchase_metadata_under_test", SCRIPT)
vpm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vpm)

SECRET = "KEY-SECRET-98765"
LOGIN = "someone@company.example"
DB = "db_secret_name"
URL = "https://odoo-test.company.example"
SOURCE_FULL = SCRIPT.read_text()


def _code_only(text):
    """Source without the module docstring and without comments (prose may name what the script avoids)."""
    import ast
    import io as _io
    import tokenize
    tree = ast.parse(text)
    doc = ast.get_docstring(tree, clean=False)
    if doc is not None:
        text = text.replace(doc, "", 1)
    kept = [t for t in tokenize.generate_tokens(_io.StringIO(text).readline) if t.type != tokenize.COMMENT]
    return tokenize.untokenize(kept)


SOURCE = _code_only(SOURCE_FULL)


def good_reply():
    f = lambda t, **k: {"string": "x", "type": t, "readonly": False, "required": False, "store": True,  # noqa: E731
                        "searchable": True, "sortable": True, **k}
    return {
        "name": f("char"), "partner_id": f("many2one", relation="res.partner"),
        "date_order": f("datetime"), "date_planned": f("datetime"),
        "user_id": f("many2one", relation="res.users"),
        "state": f("selection", selection=[["draft", "RFQ"], ["sent", "Sent"], ["to approve", "To Approve"],
                                           ["purchase", "PO"], ["done", "Locked"], ["cancel", "Cancelled"]]),
        "amount_total": f("monetary"), "currency_id": f("many2one", relation="res.currency"),
        "write_date": f("datetime"), "message_ids": f("one2many", relation="mail.message"),
        "message_main_attachment_id": f("many2one", relation="ir.attachment"),
    }


class FakeProxy:
    def __init__(self, endpoint, log, reply):
        self.endpoint, self.log, self.reply = endpoint, log, reply

    def authenticate(self, db, login, secret, ctx):
        self.log.append(("authenticate", self.endpoint, db, login))
        return 7

    def execute_kw(self, db, uid, secret, model, method, args, kwargs):
        self.log.append(("execute_kw", self.endpoint, model, method, args, kwargs))
        return self.reply


def factory_for(reply, log):
    @mark_as_test_double
    def proxy_factory(endpoint):
        return FakeProxy(endpoint, log, reply)

    def make(url, db, login, secret):
        return OdooXmlRpcTransport(url, db, login, secret, proxy_factory=proxy_factory)
    return make


VERSION = {"server_version": "17.0+e", "server_version_info": [17, 0, 0, "final", 0, "e"], "server_serie": "17.0",
           "protocol_version": 1}


def fake_preflight(calls=None, result=None):
    def fn(base_url, *a, **k):
        if calls is not None:
            calls.append(base_url)
        return dict(VERSION if result is None else result)
    return fn


def run(args, answers, *, reply=None, key=SECRET, factory=None, preflight=None):
    log, out, err = [], io.StringIO(), io.StringIO()
    answers = list(answers)
    asked = []

    def input_fn(prompt):
        asked.append(prompt)
        return answers.pop(0)

    code = vpm._run(args, input_fn=input_fn, getpass_fn=lambda p: key, out=out, err=err, require_tty=False,
                    transport_factory=factory or factory_for(good_reply() if reply is None else reply, log),
                    preflight_fn=preflight or fake_preflight())
    return code, out.getvalue(), err.getvalue(), log, asked


def full_answers(url=URL):
    return [url, DB, LOGIN, "YES", "TEST"]


# ---------------- dry run ----------------
def test_default_is_dry_run_no_prompts_no_factory_call(tmp_path):
    def boom(*a, **k):
        raise AssertionError("a transport must not be created in a dry run")
    code, out, err, log, asked = run([], [], factory=boom)
    assert code == 0 and asked == [] and "Dry run" in out and "nothing was sent" in out
    assert "3 in total" in out and "version()" in out and "fields_get" in out and "purchase.order" in out


def test_dry_run_with_report_path_creates_nothing(tmp_path):
    p = tmp_path / "r.json"
    code, *_ = run(["--json-out", str(p)], [])
    assert code == 0 and not p.exists()


def test_execute_requires_report_path():
    code, out, err, log, asked = run(["--execute"], [])
    assert code == 2 and log == [] and asked == []


# ---------------- transport security ----------------
@pytest.mark.parametrize("url", ["http://192.168.1.4:8080", "http://odoo.example", "ftp://x", "odoo.example",
                                 "https://user:pw@odoo.example", "https://odoo.example/path", "https://odoo.example?x=1",
                                 "https://", "", "https://odoo.example:notaport"])
def test_non_https_or_malformed_address_is_refused_before_the_key_prompt(tmp_path, url):
    keyed = []
    log, out, err = [], io.StringIO(), io.StringIO()
    code = vpm._run(["--execute", "--json-out", str(tmp_path / "r.json")], input_fn=lambda p: url,
                    getpass_fn=lambda p: keyed.append(1) or SECRET, out=out, err=err, require_tty=False,
                    transport_factory=factory_for(good_reply(), log),
                    preflight_fn=lambda *a, **k: pytest.fail("preflight must not run for a refused address"))
    assert code == 1 and keyed == [] and log == []
    assert "nothing was sent" in err.getvalue()
    assert SECRET not in out.getvalue() + err.getvalue()
    assert not (tmp_path / "r.json").exists()


def test_the_real_transport_refuses_http_even_if_the_script_check_were_bypassed():
    with pytest.raises(ProviderError) as ei:
        OdooXmlRpcTransport("http://192.168.1.4:8080", "d", "l", SECRET)
    assert ei.value.code == "insecure_transport" and SECRET not in ei.value.message


def test_default_transport_is_the_https_only_one():
    assert vpm.OdooXmlRpcTransport is OdooXmlRpcTransport
    assert vpm._run.__kwdefaults__["transport_factory"] is OdooXmlRpcTransport


def test_url_is_canonicalised_and_must_be_plain():
    assert vpm.parse_https_base_url(" HTTPS://Odoo.Example:8443/ ") == ("https://odoo.example:8443", None)
    assert vpm.parse_https_base_url("https://odoo.example")[0] == "https://odoo.example"


# ---------------- exact requests ----------------
def test_exactly_two_credentialed_requests_and_exact_attributes(tmp_path):
    p = tmp_path / "r.json"
    code, out, err, log, asked = run(["--execute", "--json-out", str(p)], full_answers())
    assert code == 0, err
    assert [e[0] for e in log] == ["authenticate", "execute_kw"]
    assert log[0][1].endswith("/xmlrpc/2/common") and log[1][1].endswith("/xmlrpc/2/object")
    _, _, model, method, args, kwargs = log[1]
    assert (model, method, args) == ("purchase.order", "fields_get", [])
    assert kwargs == {"attributes": ["string", "type", "readonly", "required", "relation", "selection", "store",
                                     "searchable", "sortable"]}
    assert all(e[1].startswith("https://") for e in log)


def test_prompts_order_key_asked_last_after_confirmations(tmp_path):
    order = []
    out, err = io.StringIO(), io.StringIO()
    answers = iter(full_answers())
    vpm._run(["--execute", "--json-out", str(tmp_path / "r.json")],
             input_fn=lambda p: order.append("input") or next(answers),
             getpass_fn=lambda p: order.append("key") or SECRET, out=out, err=err, require_tty=False,
             transport_factory=factory_for(good_reply(), []),
             preflight_fn=lambda u, *a, **k: order.append("preflight") or dict(VERSION))
    assert order == ["input"] * 5 + ["preflight", "key"]


@pytest.mark.parametrize("confirm", [["no"], ["YES", "test"], ["YES", "production"], ["yes", "TEST"]])
def test_no_key_and_no_request_without_both_confirmations(tmp_path, confirm):
    keyed, log = [], []
    answers = iter([URL, DB, LOGIN, *confirm])
    code = vpm._run(["--execute", "--json-out", str(tmp_path / "r.json")], input_fn=lambda p: next(answers),
                    getpass_fn=lambda p: keyed.append(1) or SECRET, out=io.StringIO(), err=io.StringIO(),
                    require_tty=False, transport_factory=factory_for(good_reply(), log),
                    preflight_fn=lambda *a, **k: pytest.fail("preflight must wait for both confirmations"))
    assert code == 1 and keyed == [] and log == []
    assert not (tmp_path / "r.json").exists()


# ---------------- credentials ----------------
def test_secret_login_and_db_never_appear_in_output_or_report(tmp_path):
    p = tmp_path / "r.json"
    code, out, err, log, asked = run(["--execute", "--json-out", str(p)], full_answers())
    text = out + err + p.read_text()
    for secret in (SECRET, LOGIN, DB):
        assert secret not in text


@pytest.mark.parametrize("exc", [ProviderError("auth_failed", "Odoo did not accept the credentials."),
                                 RuntimeError(f"boom {SECRET} {LOGIN}"), ValueError(SECRET)])
def test_errors_never_contain_credentials_and_leave_no_report(tmp_path, exc):
    def failing(url, db, login, secret):
        class T:
            def call(self, *a, **k):
                raise exc
        return T()
    p = tmp_path / "r.json"
    code, out, err, log, asked = run(["--execute", "--json-out", str(p)], full_answers(), factory=failing)
    assert code == 1 and not p.exists()
    for s in (SECRET, LOGIN):
        assert s not in out + err


def test_hidden_input_unavailable_stops_without_echo(tmp_path):
    import getpass
    import warnings as w

    def gp(prompt):
        w.warn("no tty", getpass.GetPassWarning)
        return SECRET
    log = []
    p = tmp_path / "r.json"
    answers = iter(full_answers())
    err = io.StringIO()
    code = vpm._run(["--execute", "--json-out", str(p)], input_fn=lambda q: next(answers), getpass_fn=gp,
                    out=io.StringIO(), err=err, require_tty=False, transport_factory=factory_for(good_reply(), log),
                    preflight_fn=fake_preflight())
    assert code == 1 and log == [] and not p.exists() and SECRET not in err.getvalue()


# ---------------- attribute reporting ----------------
def test_all_attributes_returned():
    res = vpm.analyse(good_reply(), "h")
    assert res["attributes_unavailable"] == [] and vpm.exit_code_for(res) == 0
    assert res["attribute_coverage"]["relation"]["applicable_fields"] == 5
    assert res["attribute_coverage"]["selection"]["applicable_fields"] == 1


def test_missing_attributes_are_reported_as_unavailable_not_assumed():
    reply = good_reply()
    for spec in reply.values():
        spec.pop("sortable")
        spec.pop("store")
    reply["name"].pop("searchable")
    reply["state"].pop("selection")
    res = vpm.analyse(reply, "h")
    cov = res["attribute_coverage"]
    assert "NOT RETURNED" in cov["sortable"]["status"] and "NOT RETURNED" in cov["store"]["status"]
    assert "PARTLY" in cov["searchable"]["status"] and cov["searchable"]["unavailable_for"] == 1
    assert "NOT RETURNED" in cov["selection"]["status"]
    assert set(res["attributes_unavailable"]) == {"sortable", "store", "searchable", "selection"}
    assert vpm.exit_code_for(res) == 3
    assert res["state_values"]["checked"] is False
    assert any(n == "store not returned" for n in res["candidates"]["name"]["notes"])


def test_malformed_attribute_values_count_as_unavailable():
    reply = good_reply()
    reply["name"]["readonly"] = "yes"
    reply["state"]["selection"] = [["draft"]]
    res = vpm.analyse(reply, "h")
    assert "readonly" not in res["fields"]["name"] and "selection" not in res["fields"]["state"]
    assert {"readonly", "selection"} <= set(res["attributes_unavailable"])


def test_state_comparison_reports_missing_and_extra():
    reply = good_reply()
    reply["state"]["selection"] = [["draft", "a"], ["purchase", "b"], ["locked", "c"]]
    sv = vpm.analyse(reply, "h")["state_values"]
    assert sv["expected_but_missing"] == ["sent", "to approve", "done", "cancel"]
    assert sv["present_but_not_in_decision"] == ["locked"]


def test_missing_candidates_and_forbidden_relations_are_flagged():
    res = vpm.analyse(good_reply(), "h")
    assert res["candidates"]["activity_state"] == {"present": False, "expected_type": "selection"}
    assert res["fields_with_forbidden_relation"] == ["message_ids", "message_main_attachment_id"]


@pytest.mark.parametrize("bad", [None, [], {}, "x", {1: {}}])
def test_bad_reply_shapes_are_rejected(bad):
    with pytest.raises(ProviderError):
        vpm.analyse(bad, "h")


def test_render_lists_unavailable_attributes():
    reply = good_reply()
    for spec in reply.values():
        spec.pop("sortable")
    out = io.StringIO()
    vpm.render(vpm.analyse(reply, "h"), out)
    assert "UNAVAILABLE (not verified): sortable" in out.getvalue()
    assert "Not verified by this run" in out.getvalue()


# ---------------- report file ----------------
def test_report_is_created_exclusively_with_owner_only_permissions(tmp_path):
    p = tmp_path / "r.json"
    code, *_ = run(["--execute", "--json-out", str(p)], full_answers())
    assert code == 0 and stat.S_IMODE(p.stat().st_mode) == 0o600
    assert '"model": "purchase.order"' in p.read_text()


def test_existing_file_or_link_is_never_overwritten_or_followed(tmp_path):
    existing = tmp_path / "e.json"
    existing.write_text("KEEP")
    code, out, err, log, asked = run(["--execute", "--json-out", str(existing)], full_answers())
    assert code == 1 and existing.read_text() == "KEEP" and log == [] and asked == []
    target = tmp_path / "t.txt"
    target.write_text("KEEP")
    link = tmp_path / "l.json"
    link.symlink_to(target)
    code, *_ = run(["--execute", "--json-out", str(link)], full_answers())
    assert code == 1 and target.read_text() == "KEEP"
    assert vpm.PendingReport.__init__ and True


def test_race_file_appearing_before_creation_is_not_overwritten(tmp_path):
    p = tmp_path / "r.json"
    rep = vpm.PendingReport(str(p))
    p.write_text("KEEP")
    with pytest.raises(vpm.ReportError):
        rep.prepare()
    assert p.read_text() == "KEEP"


def test_missing_folder_is_refused_and_unfilled_report_is_removed(tmp_path):
    with pytest.raises(vpm.ReportError):
        vpm.check_report_destination(str(tmp_path / "nope" / "r.json"))
    rep = vpm.PendingReport(str(tmp_path / "r.json"))
    rep.prepare()
    assert (tmp_path / "r.json").exists()
    rep.discard()
    assert not (tmp_path / "r.json").exists()


# ---------------- static source checks ----------------
def test_script_uses_only_the_https_only_transport_and_not_the_old_code():
    assert "verify_odoo_metadata" not in SOURCE.replace("The old verification script", "")
    assert "xmlrpc_connector" not in SOURCE and "app.config" not in SOURCE and "TEST_ODOO_URL" not in SOURCE
    assert "from app.sync.rpc_transport import DEFAULT_TIMEOUT, OdooXmlRpcTransport, build_tls_context" in SOURCE


def test_script_reads_no_environment_file_or_argument_secrets():
    for banned in ("os.environ", "getenv", "dotenv", ".env", "environ.get", "environ[", "pgpass", "sys.argv", " open(", "= open("):
        assert banned not in SOURCE, banned
    assert "--password" not in SOURCE and "--key" not in SOURCE and "--login" not in SOURCE


def test_script_cannot_ask_for_anything_but_fields_get_on_purchase_order():
    assert vpm.MODEL == "purchase.order" and vpm.METHOD == "fields_get"
    for banned in ("search_read", "check_access_rights", "'create'", '"create"', '"write"', '"unlink"', "execute_kw",
                   "message_post", "search_count", ".read(", "ENV_PRODUCTION", "ODOO_PROD", "PROD_URL"):
        assert banned not in SOURCE, banned
    assert not re.search(r"\.(create|write|unlink)\(", SOURCE)
    assert vpm.FIELD_ATTRIBUTES == ("string", "type", "readonly", "required", "relation", "selection", "store",
                                    "searchable", "sortable")


def test_script_never_weakens_tls():
    for banned in ("verify=False", "CERT_NONE", "_create_unverified_context", "check_hostname", "http://"):
        assert banned not in SOURCE.replace("http://192", ""), banned


def test_the_script_never_prints_the_secret_variable():
    for m in re.finditer(r"print\([^\n]*\bsecret\b", SOURCE):
        pytest.fail(m.group(0))
    assert "logging" not in SOURCE and "logger" not in SOURCE


# ---------------- keyless preflight ----------------
def test_preflight_runs_once_with_the_https_address_before_key_and_report(tmp_path):
    calls, order = [], []
    p = tmp_path / "r.json"
    answers = iter(full_answers("HTTPS://Odoo-Test.Company.Example/"))

    def gp(prompt):
        order.append(("key", p.exists()))
        return SECRET
    out = io.StringIO()
    code = vpm._run(["--execute", "--json-out", str(p)], input_fn=lambda q: next(answers), getpass_fn=gp, out=out,
                    err=io.StringIO(), require_tty=False, transport_factory=factory_for(good_reply(), []),
                    preflight_fn=lambda u, *a, **k: calls.append((u, p.exists())) or dict(VERSION))
    assert code == 0
    assert calls == [("https://odoo-test.company.example", False)]      # report file did not exist yet
    assert order == [("key", True)]
    report = p.read_text()
    assert '"server_version": {' in report and '"17.0+e"' in report and "passed" in report
    assert "Preflight passed" in out.getvalue() and "Server version reported" in out.getvalue()


@pytest.mark.parametrize("exc", [ProviderError("tls_failed", "The secure connection could not be verified (certificate or TLS error)."),
                                 ProviderError("timeout", "The Odoo request timed out."),
                                 RuntimeError(f"boom {SECRET} {LOGIN} {DB}")])
def test_preflight_failure_stops_before_key_report_and_credentialed_requests(tmp_path, exc):
    keyed, log = [], []
    p = tmp_path / "r.json"
    answers = iter(full_answers())
    out, err = io.StringIO(), io.StringIO()

    def failing(*a, **k):
        raise exc
    code = vpm._run(["--execute", "--json-out", str(p)], input_fn=lambda q: next(answers),
                    getpass_fn=lambda q: keyed.append(1) or SECRET, out=out, err=err, require_tty=False,
                    transport_factory=factory_for(good_reply(), log), preflight_fn=failing)
    assert code == 1 and keyed == [] and log == [] and not p.exists()
    assert "no API key was requested" in err.getvalue()
    for s in (SECRET, LOGIN, DB):
        assert s not in out.getvalue() + err.getvalue()


class _FakeProxy:
    instances = []

    def __init__(self, endpoint, transport=None, allow_none=None):
        self.endpoint, self.transport, self.allow_none = endpoint, transport, allow_none
        self.calls = []
        _FakeProxy.instances.append(self)

    def version(self, *args):
        self.calls.append(args)
        return _FakeProxy.reply


@pytest.fixture
def fake_proxy(monkeypatch):
    _FakeProxy.instances = []
    _FakeProxy.reply = dict(VERSION)
    monkeypatch.setattr(vpm.xmlrpc.client, "ServerProxy", _FakeProxy)
    return _FakeProxy


def test_real_preflight_is_keyless_https_and_uses_the_verifying_tls_context(fake_proxy):
    import ssl
    assert vpm.version_preflight(URL) == VERSION
    (proxy,) = fake_proxy.instances
    assert proxy.endpoint == URL + "/xmlrpc/2/common" and proxy.calls == [()]      # version() with NO arguments
    ctx = proxy.transport.context
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is True
    assert ctx.minimum_version >= ssl.TLSVersion.TLSv1_2
    assert isinstance(proxy.transport, vpm.xmlrpc.client.SafeTransport)


@pytest.mark.parametrize("url", ["http://192.168.1.4:8080", "http://odoo.example", "ftp://x", "", "https://u:p@odoo.example"])
def test_real_preflight_refuses_non_https_before_building_a_proxy(fake_proxy, url):
    with pytest.raises(ProviderError) as ei:
        vpm.version_preflight(url)
    assert ei.value.code == "insecure_transport" and fake_proxy.instances == []


@pytest.mark.parametrize("exc, code", [
    (__import__("ssl").SSLCertVerificationError("bad cert KEY-SECRET"), "tls_failed"),
    (__import__("ssl").SSLError("x"), "tls_failed"),
    (TimeoutError("t"), "timeout"),
    (__import__("socket").gaierror("name"), "host_unresolved"),
    (ConnectionRefusedError("r"), "connection_failed"),
    (OSError("o KEY-SECRET"), "connection_failed"),
    (__import__("xmlrpc.client").client.ProtocolError("u", 502, "Bad Gateway KEY-SECRET", {}), "http_status"),
    (__import__("xmlrpc.client").client.Fault(1, "server text KEY-SECRET"), "api_error"),
    (__import__("xml.parsers.expat", fromlist=["x"]).ExpatError("x"), "bad_response"),
])
def test_real_preflight_maps_errors_to_fixed_text_without_leaking(fake_proxy, monkeypatch, exc, code):
    def boom(self, *a):
        raise exc
    monkeypatch.setattr(fake_proxy, "version", boom)
    with pytest.raises(ProviderError) as ei:
        vpm.version_preflight(URL)
    assert ei.value.code == code and "KEY-SECRET" not in ei.value.message and "server text" not in ei.value.message
    assert str(ei.value) == ei.value.message


@pytest.mark.parametrize("reply", [None, [], "17.0", {}, {"other": 1}, {"server_version": 5.5}])
def test_real_preflight_rejects_bad_replies(fake_proxy, reply):
    fake_proxy.reply = reply
    with pytest.raises(ProviderError) as ei:
        vpm.version_preflight(URL)
    assert ei.value.code == "bad_response"


def test_real_preflight_keeps_only_the_four_version_keys_and_drops_odd_values(fake_proxy):
    fake_proxy.reply = {"server_version": "17.0", "server_serie": "17.0", "server_version_info": [17, {"x": 1}],
                        "protocol_version": True, "database_list": ["secret_db"], "extra": "x"}
    assert vpm.version_preflight(URL) == {"server_version": "17.0", "server_serie": "17.0"}


def test_non_17_version_is_flagged_not_assumed():
    out = io.StringIO()
    vpm.render(vpm.analyse(good_reply(), "h", {"server_version": "16.0"}), out)
    assert "not an Odoo 17 version string" in out.getvalue()


def test_preflight_function_has_no_credential_inputs_and_tls_is_not_weakened():
    import ast
    import inspect
    tree = ast.parse(SOURCE_FULL)
    src = "".join(ast.get_source_segment(SOURCE_FULL, n) for n in tree.body
                  if getattr(n, "name", "") in ("version_preflight", "_VerifyingTransport"))
    assert list(inspect.signature(vpm.version_preflight).parameters) == ["base_url", "timeout"]
    for banned in ("secret", "login", "db", "key", "authenticate", "password", "context=None", "ssl._create"):
        assert banned not in src.replace("keyless", ""), banned
    assert "build_tls_context()" in src and "SafeTransport" in src
    assert "xmlrpc.client.Transport(" not in SOURCE and "http.client.HTTPConnection" not in SOURCE
    assert vpm.COMMON_PATH == "/xmlrpc/2/common" and SOURCE.count("proxy.version()") == 1 and SOURCE.count("proxy.") == 1


def test_preflight_module_defaults_use_the_real_function():
    assert vpm._run.__kwdefaults__["preflight_fn"] is vpm.version_preflight
