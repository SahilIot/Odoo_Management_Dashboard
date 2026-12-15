"""Transport restriction tests. A fake proxy replaces the network; no socket is ever opened."""
import re
import xmlrpc.client
from pathlib import Path

import pytest

from app.sync.odoo_provider import OdooReadOnlyProvider
from app.sync.provider import ProviderError
from app.sync.rpc_transport import (TRANSPORT_METHODS, OdooXmlRpcTransport, _SafeTransport, build_tls_context,
                                    mark_as_test_double)

ROOT = Path(__file__).resolve().parents[1]
SECRET = "key-SECRET-12345"
URL = "https://odoo-test.company.example"
MODELS = ["purchase.order", "project.task", "maintenance.request", "quality.alert", "helpdesk.ticket"]


class FakeProxy:
    def __init__(self, endpoint, log, behaviour):
        self.endpoint, self.log, self.behaviour = endpoint, log, behaviour

    def authenticate(self, db, login, secret, ctx):
        self.log.append(("authenticate", self.endpoint))
        return self.behaviour.get("uid", 7)

    def execute_kw(self, db, uid, secret, model, method, args, kwargs):
        self.log.append(("execute_kw", model, method, args, kwargs, uid))
        exc = self.behaviour.get("raise")
        if exc:
            raise exc
        return self.behaviour.get("result", [])


def make(**behaviour):
    log = []

    @mark_as_test_double
    def factory(endpoint):
        return FakeProxy(endpoint, log, behaviour)

    return OdooXmlRpcTransport(URL, "db", "user@x", SECRET, proxy_factory=factory), log


def test_only_two_methods_are_in_the_allowlist():
    assert TRANSPORT_METHODS == {"fields_get", "search_read"}


@pytest.mark.parametrize("method", ["create", "write", "unlink", "copy", "read", "search", "name_create", "action_confirm",
                                    "message_post", "check_access_rights", "execute", "__getattr__", "fields_get ", "SEARCH_READ", ""])
def test_write_create_unlink_and_arbitrary_methods_are_rejected_before_any_io(method):
    t, log = make()
    with pytest.raises(ProviderError) as e:
        t.call("purchase.order", method, [], {})
    assert e.value.code == "method_not_allowed" and log == []


@pytest.mark.parametrize("model", ["res.users", "res.partner", "mail.message", "ir.attachment", "hr.employee", "ir.config_parameter", "", "purchase.order.line"])
def test_models_outside_the_five_are_rejected_before_any_io(model):
    t, log = make()
    with pytest.raises(ProviderError) as e:
        t.call(model, "search_read", [[]], {"fields": ["id"]})
    assert e.value.code == "model_not_allowed" and log == []


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("method", ["fields_get", "search_read"])
def test_permitted_calls_authenticate_once_then_execute(model, method):
    t, log = make(result=[{"id": 1}])
    assert t.call(model, method, [[]], {"fields": ["id"]}) == [{"id": 1}]
    t.call(model, method, [[]], {})
    assert [e[0] for e in log] == ["authenticate", "execute_kw", "execute_kw"]
    assert log[0][1] == URL + "/xmlrpc/2/common" and log[1][2] == method and log[1][5] == 7


@pytest.mark.parametrize("args,kwargs", [("x", {}), ([], "x"), (None, {}), ([], None), ((), {})])
def test_malformed_arguments_are_rejected(args, kwargs):
    t, log = make()
    with pytest.raises(ProviderError) as e:
        t.call("purchase.order", "search_read", args, kwargs)
    assert e.value.code == "bad_request" and log == []


@pytest.mark.parametrize("url", ["http://192.168.1.4:8080", "http://odoo.example", "HTTP://x", "ftp://x", "https://u:p@host", "", "host"])
def test_plain_http_and_bad_addresses_are_refused_at_construction(url):
    with pytest.raises(ProviderError) as e:
        OdooXmlRpcTransport(url, "db", "u", SECRET)
    assert e.value.code == "insecure_transport" and SECRET not in e.value.message


@pytest.mark.parametrize("db,login,key", [("", "u", "k"), ("d", " ", "k"), ("d", "u", ""), (None, "u", "k")])
def test_all_credentials_are_required(db, login, key):
    with pytest.raises(ProviderError):
        OdooXmlRpcTransport(URL, db, login, key)


@pytest.mark.parametrize("timeout", [0, -1, 121, True, "5", None])
def test_timeout_must_be_sane(timeout):
    with pytest.raises(ProviderError):
        OdooXmlRpcTransport(URL, "db", "u", SECRET, timeout=timeout)


def test_repr_and_str_hide_the_credentials():
    t, _ = make()
    for text in (repr(t), str(t), f"{t}"):
        assert SECRET not in text and "user@x" not in text and "company.example" not in text


def test_custom_proxy_factory_needs_the_test_mark():
    with pytest.raises(ProviderError):
        OdooXmlRpcTransport(URL, "db", "u", SECRET, proxy_factory=lambda e: None)


@pytest.mark.parametrize("uid", [False, 0, None, "7", -1])
def test_failed_authentication_is_reported_without_secrets(uid):
    t, log = make(uid=uid)
    with pytest.raises(ProviderError) as e:
        t.call("purchase.order", "fields_get", [], {})
    assert e.value.code == "auth_failed" and SECRET not in e.value.message and [x[0] for x in log] == ["authenticate"]


@pytest.mark.parametrize("exc,code", [
    (xmlrpc.client.Fault(1, f"boom {SECRET}"), "api_error"),
    (TimeoutError(SECRET), "timeout"),
    (ConnectionRefusedError(SECRET), "connection_failed"),
    (xmlrpc.client.ProtocolError("h", 500, SECRET, {}), "connection_failed"),
])
def test_failures_become_codes_and_never_leak_text(exc, code):
    t, _ = make(raise_=None, **{"raise": exc})
    with pytest.raises(ProviderError) as e:
        t.call("purchase.order", "search_read", [[]], {"fields": ["id"]})
    assert e.value.code == code and SECRET not in e.value.message and e.value.__cause__ is None
    assert e.value.__suppress_context__ is True


def test_tls_context_always_verifies():
    import ssl
    c = build_tls_context()
    assert c.verify_mode == ssl.CERT_REQUIRED and c.check_hostname is True
    assert _SafeTransport(5).context.verify_mode == ssl.CERT_REQUIRED


def test_default_transport_is_the_verifying_https_one():
    t = OdooXmlRpcTransport(URL, "db", "u", SECRET)
    proxy = t._proxy("/xmlrpc/2/object")
    assert isinstance(proxy._ServerProxy__transport, _SafeTransport)


def test_provider_over_the_real_transport_class_issues_only_reads():
    t, log = make(result=[])
    p = OdooReadOnlyProvider(t)
    p.fetch_page("purchase.order", ("name",))
    assert {e[2] for e in log if e[0] == "execute_kw"} == {"search_read"}


def test_source_has_a_single_execute_kw_and_no_write_patterns_or_credential_channels():
    code = re.sub(r'"""[\s\S]*?"""', "", (ROOT / "app" / "sync" / "rpc_transport.py").read_text())
    assert code.count("execute_kw") == 1
    assert not re.search(r"\.create\(|\.write\(|\.unlink\(|message_post|odoo_mcp_server", code)
    for banned in ("os.environ", "getenv", "dotenv", "CERT_NONE", "verify=False", "_create_unverified_context", "open("):
        assert banned not in code


def test_execute_kw_appears_in_no_other_dashboard_module():
    allowed = {ROOT / "app" / "odoo" / "xmlrpc_connector.py", ROOT / "app" / "sync" / "rpc_transport.py"}
    offenders = [p for p in (ROOT / "app").rglob("*.py") if p not in allowed and "execute_kw" in p.read_text()]
    assert offenders == []


def test_no_module_other_than_the_transport_imports_xmlrpc():
    for p in (ROOT / "app" / "sync").rglob("*.py"):
        if p.name != "rpc_transport.py":
            assert "xmlrpc" not in p.read_text(), p
