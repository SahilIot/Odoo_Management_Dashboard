import http.client
import re
import socket
import ssl
import xmlrpc.client
from pathlib import Path
from xml.parsers.expat import ExpatError

import pytest

import app.odoo.xmlrpc_connector as xc
from app.odoo.xmlrpc_connector import (
    ACCESS_OPERATIONS, APPROVED_MODELS, FIXED_ODOO_URL, OdooAccessDenied, OdooAuthenticationError,
    OdooConfigurationError, OdooConnectionError, OdooDisallowedOperation, OdooModelUnavailable,
    OdooProtocolError, XmlRpcConnector, mark_as_test_double,
)

SECRET = "TopSecretKey-9f3a"
COMMON = FIXED_ODOO_URL + "/xmlrpc/2/common"
OBJECT = FIXED_ODOO_URL + "/xmlrpc/2/object"
ROOT = Path(__file__).resolve().parents[1]


class FakeCommon:
    def __init__(self):
        self.calls = []
        self.version_result = {"server_version": "17.0+e", "server_version_info": [17, 0, 0, "final", 0, "e"],
                               "server_serie": "17.0", "protocol_version": 1, "extra": "dropped"}
        self.auth_result = 224
        self.raise_exc = None

    def version(self):
        self.calls.append(("version",))
        if self.raise_exc:
            raise self.raise_exc
        return self.version_result

    def authenticate(self, db, login, secret, ctx):
        self.calls.append(("authenticate", db, login, secret, ctx))
        if self.raise_exc:
            raise self.raise_exc
        return self.auth_result


class FakeObject:
    def __init__(self):
        self.calls = []
        self.missing = set()
        self.rights = {}        # (model, op) -> bool
        self.fields = {}
        self.raise_exc = None
        self.fault_for = {}

    def execute_kw(self, db, uid, secret, model, method, args, kwargs):
        self.calls.append((db, uid, secret, model, method, args, kwargs))
        if self.raise_exc:
            raise self.raise_exc
        if model in self.fault_for:
            raise self.fault_for[model]
        if model in self.missing:
            raise xmlrpc.client.Fault(1, f"Traceback...\nKeyError: '{model}'\nObject {model} doesn't exist")
        if method == "check_access_rights":
            return self.rights.get((model, args[0]), args[0] == "read")
        if method == "fields_get":
            return self.fields.get(model, {"name": {"string": "Name", "type": "char", "readonly": False,
                                                    "required": True, "extra_junk": 1},
                                           "partner_id": {"string": "Partner", "type": "many2one",
                                                          "relation": "res.partner", "readonly": False, "required": False}})
        raise AssertionError(f"unexpected method {method}")


class Fakes:
    def __init__(self):
        self.common, self.object, self.urls = FakeCommon(), FakeObject(), []

    @mark_as_test_double
    def factory(self, url):
        self.urls.append(url)
        return self.common if url.endswith("/xmlrpc/2/common") else self.object


def make(fakes=None, uid=224, **kw):
    fakes = fakes or Fakes()
    kw.setdefault("environment", "test")  # the fixed address is the plain-HTTP TEST server
    c = XmlRpcConnector(FIXED_ODOO_URL, "somedb", "claude@nem.co.in", SECRET, uid=uid,
                        proxy_factory=fakes.factory, **kw)
    return c, fakes


# ---- connection handling -------------------------------------------------------------------
def test_endpoints_are_the_two_fixed_xmlrpc_paths():
    c, f = make()
    assert c.endpoints == (COMMON, OBJECT)
    c.server_version(); c.check_access("project.task", "read")
    assert set(f.urls) == {COMMON, OBJECT}


def test_version_returns_only_known_keys_and_sends_no_credentials():
    c, f = make()
    v = c.server_version()
    assert v["server_version"] == "17.0+e" and "extra" not in v
    assert f.common.calls == [("version",)]


@pytest.mark.parametrize("exc,expected", [
    (ConnectionRefusedError(), "refused"),
    (TimeoutError(), "timed out"),
    (socket.timeout(), "timed out"),
    (socket.gaierror(), "resolved"),
    (ssl.SSLError(), "TLS"),
    (http.client.BadStatusLine("x"), "malformed"),
    (OSError(101, "Network is unreachable"), "network error"),
    (xmlrpc.client.ProtocolError("u", 404, "Not Found", {}), "HTTP 404"),
])
def test_connection_failures_become_clear_errors(exc, expected):
    c, f = make()
    f.common.raise_exc = exc
    with pytest.raises(OdooConnectionError) as e:
        c.server_version()
    assert expected in str(e.value)


@pytest.mark.parametrize("exc", [ExpatError("not well-formed"), xmlrpc.client.ResponseError()])
def test_non_xmlrpc_reply_is_a_protocol_error(exc):
    c, f = make()
    f.common.raise_exc = exc
    with pytest.raises(OdooProtocolError):
        c.server_version()


def test_bad_version_shape_is_rejected():
    c, f = make()
    f.common.version_result = ["not", "a", "dict"]
    with pytest.raises(OdooProtocolError):
        c.server_version()


def test_timeout_is_applied_to_the_real_transport_without_network():
    t = xc._Transport(7.0)
    assert t.make_connection("localhost:1").timeout == 7.0
    s = xc._SafeTransport(9.0)
    assert s.make_connection("localhost:1").timeout == 9.0


def test_https_warning_logic():
    c, _ = make()
    assert c.is_encrypted is False and "NOT encrypted" in c.transport_warning
    s = XmlRpcConnector("https://odoo.example:8443", "d", "l", SECRET, proxy_factory=Fakes().factory)
    assert s.is_encrypted and s.transport_warning is None
    assert s.endpoints[0] == "https://odoo.example:8443/xmlrpc/2/common"


@pytest.mark.parametrize("url", ["", "ftp://h", "http://user:pw@h:1", "http://h:1/odoo", "http://h:1/?x=1", "not a url"])
def test_invalid_urls_rejected(url):
    with pytest.raises(OdooConfigurationError):
        XmlRpcConnector(url, "d", "l", SECRET)


@pytest.mark.parametrize("kw", [{"db": ""}, {"login": " "}, {"secret": ""}, {"uid": 0}, {"uid": True}, {"timeout": 0}, {"timeout": 999}])
def test_invalid_arguments_rejected_without_leaking(kw):
    args = dict(url=FIXED_ODOO_URL, db="d", login="l", secret=SECRET, environment="test")
    args.update(kw)
    with pytest.raises(OdooConfigurationError) as e:
        XmlRpcConnector(**args)
    assert SECRET not in str(e.value)


# ---- authentication --------------------------------------------------------------------------
def test_authenticate_success_stores_uid_and_sends_expected_request():
    c, f = make(uid=None)
    assert c.uid is None and c.ensure_uid() == 224 and c.uid == 224
    assert f.common.calls == [("authenticate", "somedb", "claude@nem.co.in", SECRET, {})]


def test_supplied_uid_means_no_authenticate_request():
    c, f = make(uid=224)
    assert c.ensure_uid() == 224
    assert f.common.calls == []


@pytest.mark.parametrize("bad", [False, None])
def test_authentication_failure_is_clear(bad):
    c, f = make(uid=None)
    f.common.auth_result = bad
    with pytest.raises(OdooAuthenticationError) as e:
        c.authenticate()
    assert "rejected" in str(e.value) and SECRET not in str(e.value)


@pytest.mark.parametrize("bad", ["224", 0, -3, True, 1.5])
def test_authentication_unexpected_shape(bad):
    c, f = make(uid=None)
    f.common.auth_result = bad
    with pytest.raises(OdooProtocolError):
        c.authenticate()


def test_access_denied_fault_during_calls_is_an_authentication_error():
    c, f = make()
    f.object.raise_exc = xmlrpc.client.Fault(4, f"odoo.exceptions.AccessDenied: Access Denied {SECRET}")
    with pytest.raises(OdooAuthenticationError) as e:
        c.check_access("project.task", "read")
    assert SECRET not in str(e.value)


def test_calls_need_a_uid():
    c, f = make(uid=None)
    with pytest.raises(OdooAuthenticationError):
        c.check_access("project.task", "read")
    assert f.object.calls == []


# ---- allowlist --------------------------------------------------------------------------------
@pytest.mark.parametrize("method", ["search_read", "search_count", "read_group", "read", "search", "create", "write",
                                    "unlink", "message_post", "copy", "name_search", "action_confirm", "execute", "",
                                    "check_access_rights ", "FIELDS_GET"])
def test_non_allowlisted_methods_refused_before_any_request(method):
    c, f = make()
    with pytest.raises(OdooDisallowedOperation):
        c._execute("project.task", method, [], {})
    assert f.object.calls == [] and f.urls == []


def test_public_surface_has_no_generic_execute_interface():
    public = {n for n in dir(XmlRpcConnector) if not n.startswith("_")}
    assert public == {"base_url", "endpoints", "environment", "is_encrypted", "transport_warning", "uid", "server_version", "authenticate",
                      "ensure_uid", "check_access", "fields_metadata"}


@pytest.mark.parametrize("op", ["search", "read ", "READ", "", "create,write", "unlink; drop", "browse"])
def test_unapproved_operations_refused(op):
    c, f = make()
    with pytest.raises(OdooDisallowedOperation):
        c.check_access("project.task", op)
    assert f.object.calls == []


# ---- approved models --------------------------------------------------------------------------
@pytest.mark.parametrize("model", ["res.users", "res.partner", "mail.message", "mail.followers", "ir.attachment",
                                   "hr.employee", "ir.model", "project.task ", "Project.Task", "", "project.project",
                                   "purchase.order.line"])
def test_unapproved_models_refused_before_any_request(model):
    c, f = make()
    with pytest.raises(OdooDisallowedOperation):
        c.check_access(model, "read")
    with pytest.raises(OdooDisallowedOperation):
        c.fields_metadata(model)
    assert f.object.calls == []


def test_the_five_approved_models_exactly():
    assert APPROVED_MODELS == ("purchase.order", "project.task", "maintenance.request", "quality.alert", "helpdesk.ticket")


# ---- request structure ------------------------------------------------------------------------
def test_permission_check_request_structure():
    c, f = make()
    for model in APPROVED_MODELS:
        for op in ACCESS_OPERATIONS:
            c.check_access(model, op)
    assert len(f.object.calls) == 20
    for (db, uid, secret, model, method, args, kwargs), (m, op) in zip(
            f.object.calls, [(m, o) for m in APPROVED_MODELS for o in ACCESS_OPERATIONS]):
        assert (db, uid, secret, model, method, args, kwargs) == (
            "somedb", 224, SECRET, m, "check_access_rights", [op], {"raise_exception": False})


def test_access_check_returns_booleans_and_rejects_other_shapes():
    c, f = make()
    f.object.rights[("project.task", "write")] = True
    assert c.check_access("project.task", "write") is True
    assert c.check_access("project.task", "read") is True
    f.object.rights[("project.task", "unlink")] = "yes"
    with pytest.raises(OdooProtocolError):
        c.check_access("project.task", "unlink")


def test_fields_request_structure_and_minimum_metadata():
    c, f = make()
    meta = c.fields_metadata("purchase.order")
    assert f.object.calls == [("somedb", 224, SECRET, "purchase.order", "fields_get", [],
                               {"attributes": ["string", "type", "readonly", "required", "relation"]})]
    assert meta["name"] == {"string": "Name", "type": "char", "readonly": False, "required": True}
    assert meta["partner_id"]["relation"] == "res.partner"
    assert "extra_junk" not in meta["name"]


def test_fields_unexpected_shape():
    c, f = make()
    f.object.fields["project.task"] = ["x"]
    with pytest.raises(OdooProtocolError):
        c.fields_metadata("project.task")
    f.object.fields["project.task"] = {"a": "not a dict"}
    with pytest.raises(OdooProtocolError):
        c.fields_metadata("project.task")


# ---- missing model / access errors ----------------------------------------------------------
def test_missing_model_is_reported_clearly():
    c, f = make()
    f.object.missing.add("helpdesk.ticket")
    with pytest.raises(OdooModelUnavailable) as e:
        c.check_access("helpdesk.ticket", "read")
    assert "helpdesk.ticket" in str(e.value)
    with pytest.raises(OdooModelUnavailable):
        c.fields_metadata("helpdesk.ticket")
    assert c.check_access("project.task", "read") is True


def test_model_access_error_is_not_an_authentication_error():
    c, f = make()
    f.object.fault_for["quality.alert"] = xmlrpc.client.Fault(5, "odoo.exceptions.AccessError: not allowed to access Quality Alert")
    with pytest.raises(OdooAccessDenied):
        c.fields_metadata("quality.alert")


def test_unknown_fault_is_a_protocol_error_with_a_fixed_message_and_no_server_text():
    c, f = make()
    f.object.raise_exc = xmlrpc.client.Fault(2, "line1\nline2\nValueError: boom " + SECRET + " " + "x" * 500)
    with pytest.raises(OdooProtocolError) as e:
        c.check_access("project.task", "read")
    msg = str(e.value)
    assert msg == "Odoo returned an error that this tool does not recognise. Details were withheld."
    assert SECRET not in msg and "boom" not in msg and "line1" not in msg and "ValueError" not in msg


@pytest.mark.parametrize("fault_text", [
    "odoo.exceptions.AccessDenied: SERVER-TEXT-1",
    "KeyError: SERVER-TEXT-2 Object x doesn't exist",
    "odoo.exceptions.AccessError: SERVER-TEXT-3 not allowed to access",
    "something else SERVER-TEXT-4",
])
def test_no_fault_category_copies_server_text_into_the_message(fault_text):
    c, f = make()
    f.object.raise_exc = xmlrpc.client.Fault(1, fault_text)
    with pytest.raises(Exception) as e:
        c.check_access("project.task", "read")
    assert "SERVER-TEXT" not in str(e.value) and "SERVER-TEXT" not in repr(e.value)


# ---- redaction --------------------------------------------------------------------------------
def test_secret_never_in_repr_or_str_or_exceptions():
    c, f = make()
    assert SECRET not in repr(c) and SECRET not in str(c) and "***" in repr(c)
    for exc in (xmlrpc.client.Fault(1, "AccessDenied " + SECRET), xmlrpc.client.Fault(1, "KeyError " + SECRET),
                xmlrpc.client.Fault(1, "AccessError " + SECRET), xmlrpc.client.Fault(1, "other " + SECRET),
                OSError(SECRET), ConnectionRefusedError(SECRET), ssl.SSLError(SECRET), ExpatError(SECRET)):
        f.object.raise_exc = exc
        with pytest.raises(Exception) as e:
            c.check_access("project.task", "read")
        assert SECRET not in str(e.value) and SECRET not in repr(e.value)
        assert e.value.__cause__ is None


def test_secret_not_in_exception_chain_context_text():
    c, f = make()
    f.object.raise_exc = xmlrpc.client.Fault(1, "other " + SECRET)
    with pytest.raises(OdooProtocolError) as e:
        c.check_access("project.task", "read")
    assert e.value.__suppress_context__ is True


# ---- no business data, no writes ------------------------------------------------------------
def test_full_exercise_only_uses_two_metadata_methods():
    c, f = make()
    for m in APPROVED_MODELS:
        for op in ACCESS_OPERATIONS:
            c.check_access(m, op)
        c.fields_metadata(m)
    assert {call[4] for call in f.object.calls} == {"check_access_rights", "fields_get"}
    assert len(f.object.calls) == 25


def test_source_has_no_record_reading_or_writing_calls():
    text = (ROOT / "app" / "odoo" / "xmlrpc_connector.py").read_text()
    code = re.sub(r'"""[\s\S]*?"""', "", text)
    assert not re.search(r"\.(search_read|search_count|read_group|search|read|create|write|unlink|message_post)\(", code)
    for banned in ("mail.message", "ir.attachment", "hr.employee", "res.users", "os.environ", "dotenv", ".env"):
        assert banned not in code
    assert code.count("execute_kw") == 1
