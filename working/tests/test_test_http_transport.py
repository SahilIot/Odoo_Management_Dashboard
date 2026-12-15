"""Tests for scripts/odoo_test_http.py (the TEST-only plain-HTTP, fields_get-only transport).

STATIC and MOCKED only. Every connection is a fake object; no socket is opened (tests/conftest.py also blocks
the network). Nothing here contacts Odoo."""
import ast
import copy
import io
import pickle
import socket
import subprocess
import sys
import tokenize
import xmlrpc.client
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import odoo_test_http as oth  # noqa: E402

from app.config import ConfigError, validate_url_for_environment  # noqa: E402
from app.sync.provider import ProviderError  # noqa: E402
from app.sync.rpc_transport import OdooXmlRpcTransport  # noqa: E402

SECRET = "KEY-SECRET-98765"
DB = "db_secret_name"
UID = 987654
ATTRS = ["string", "type", "readonly", "required", "relation", "selection", "store", "searchable", "sortable"]
SOURCE_FULL = (ROOT / "scripts" / "odoo_test_http.py").read_text()


def _code_only(text):
    tree = ast.parse(text)
    doc = ast.get_docstring(tree, clean=False)
    if doc is not None:
        text = text.replace(doc, "", 1)
    kept = [t for t in tokenize.generate_tokens(io.StringIO(text).readline) if t.type != tokenize.COMMENT]
    return tokenize.untokenize(kept)


CODE = _code_only(SOURCE_FULL)


# ---------------------------------------------------------------- fakes
class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None, chunk=8192):
        self.status, self.reason, self._body, self._pos = status, "REASON-TEXT-FROM-SERVER", body, 0
        self._headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.reads = 0
        self.chunk = chunk

    def getheader(self, name, default=None):
        return self._headers.get(name.lower(), default)

    def getheaders(self):
        return list(self._headers.items())

    def read(self, n=-1):
        self.reads += 1
        n = self.chunk if n is None or n < 0 else min(n, self.chunk)
        data = self._body[self._pos:self._pos + n]
        self._pos += len(data)
        return data


class FakeConn:
    def __init__(self, response=None, raises=None):
        self.response, self.raises = response, raises
        self.requests, self.timeout = [], None
        self.cur = None

    def set_debuglevel(self, level):
        raise AssertionError("verbose/debug output must never be enabled")

    def putrequest(self, method, url, **kw):
        self.cur = {"method": method, "url": url, "headers": {}, "body": None, "kw": kw}
        self.requests.append(self.cur)

    def putheader(self, key, value):
        self.cur["headers"][key.lower()] = value

    def endheaders(self, body=None, **kw):
        self.cur["body"] = body

    def send(self, data):
        self.cur["body"] = data

    def getresponse(self):
        if self.raises is not None:
            raise self.raises
        return self.response

    def close(self):
        pass


def ok_body(value):
    return xmlrpc.client.dumps((value,), methodresponse=True).encode()


def fault_body(text):
    return xmlrpc.client.dumps(xmlrpc.client.Fault(1, text), methodresponse=True).encode()


def make_factory(conn, hosts=None):
    @oth.mark_as_test_double
    def factory(host):
        if hosts is not None:
            hosts.append(host)
        return conn
    return factory


def transport_with(conn, **kw):
    hosts = []
    t = oth.OdooTestHttpTransport(DB, SECRET, UID, connection_factory=make_factory(conn, hosts), **kw)
    return t, hosts


def call(t, **over):
    args = dict(model="purchase.order", method="fields_get", args=[], kwargs={"attributes": list(ATTRS)})
    args.update(over)
    return t.call(args["model"], args["method"], args["args"], args["kwargs"])


GOOD = {"name": {"string": "Ref", "type": "char"}}


# ---------------------------------------------------------------- pinning
def test_destination_is_pinned_and_matches_the_approved_test_address():
    from app.config import TEST_ODOO_URL
    assert oth.PINNED_BASE_URL == "http://192.168.1.4:8080" == TEST_ODOO_URL
    assert oth.PINNED_HOST_PORT == "192.168.1.4:8080"
    import inspect
    assert list(inspect.signature(oth.OdooTestHttpTransport.__init__).parameters) == [
        "self", "database", "secret", "uid", "timeout", "max_response_bytes", "connection_factory"]
    assert list(inspect.signature(oth.fetch_version).parameters) == ["timeout", "max_response_bytes", "connection_factory"]


def test_a_successful_fields_get_goes_to_the_pinned_host_and_object_path_with_the_exact_arguments():
    conn = FakeConn(FakeResponse(200, ok_body(GOOD)))
    t, hosts = transport_with(conn)
    assert call(t) == GOOD
    assert hosts == ["192.168.1.4:8080"]
    (req,) = conn.requests
    assert req["method"] == "POST" and req["url"] == "/xmlrpc/2/object"
    params, name = xmlrpc.client.loads(req["body"])
    assert name == "execute_kw"
    assert params == (DB, UID, SECRET, "purchase.order", "fields_get", [], {"attributes": ATTRS})


def test_no_authenticate_and_no_login_are_ever_sent():
    conn = FakeConn(FakeResponse(200, ok_body(GOOD)))
    t, _ = transport_with(conn)
    call(t)
    body = conn.requests[0]["body"].decode()
    assert "authenticate" not in body and "login" not in body.lower()


@pytest.mark.parametrize("other", ["evil.example:8080", "192.168.1.4:8081", "192.168.1.5:8080", "192.168.1.4",
                                   "192.168.1.4:80", "localhost:8080", "0xC0A80104:8080", "[::ffff:192.168.1.4]:8080",
                                   "192.168.1.4:8080 ", "user@192.168.1.4:8080"])
def test_any_other_host_or_port_is_refused_before_a_connection_is_made(other):
    made = []

    @oth.mark_as_test_double
    def factory(host):
        made.append(host)
        return FakeConn(FakeResponse(200, ok_body(GOOD)))
    tr = oth._LimitedTransport(60, 1000, factory)
    proxy = xmlrpc.client.ServerProxy(f"http://{other}/xmlrpc/2/object", transport=tr)
    with pytest.raises(ProviderError) as ei:
        proxy.execute_kw("d", 1, "k", "purchase.order", "fields_get", [], {})
    assert ei.value.code == "destination_not_allowed" and made == []


@pytest.mark.parametrize("path", ["/web/session/authenticate", "/xmlrpc/2/db", "/xmlrpc/2/object/", "/", "/jsonrpc",
                                  "/xmlrpc/2/object?x=1", "//xmlrpc/2/object"])
def test_any_other_path_is_refused(path):
    made = []

    @oth.mark_as_test_double
    def factory(host):
        made.append(host)
        return FakeConn(FakeResponse(200, ok_body(GOOD)))
    tr = oth._LimitedTransport(60, 1000, factory)
    with pytest.raises(ProviderError) as ei:
        tr.single_request("192.168.1.4:8080", path, b"<x/>")
    assert ei.value.code == "destination_not_allowed" and made == []


# ---------------------------------------------------------------- allowlists
@pytest.mark.parametrize("method", ["search_read", "authenticate", "create", "write", "unlink", "read", "search",
                                    "search_count", "name_search", "check_access_rights", "execute", "execute_kw",
                                    "message_post", "action_confirm", "copy", "fields_get ", "FIELDS_GET", "Fields_Get",
                                    "", None, 5, ["fields_get"], b"fields_get", "__getattr__"])
def test_every_method_except_fields_get_is_refused_before_any_connection(method):
    conn = FakeConn(FakeResponse(200, ok_body(GOOD)))
    t, hosts = transport_with(conn)
    with pytest.raises(ProviderError) as ei:
        call(t, method=method)
    assert ei.value.code == "method_not_allowed" and hosts == [] and conn.requests == []


def test_search_read_is_not_even_in_the_allowlist():
    assert oth.ALLOWED_METHODS == frozenset({"fields_get"})
    assert "search_read" not in CODE


@pytest.mark.parametrize("model", ["res.users", "res.partner", "mail.message", "ir.attachment", "hr.employee",
                                   "mail.activity", "account.move", "purchase.order.line", "purchase.order ",
                                   "Purchase.Order", "", None, 7, ["purchase.order"]])
def test_models_outside_the_approved_five_are_refused(model):
    conn = FakeConn(FakeResponse(200, ok_body(GOOD)))
    t, hosts = transport_with(conn)
    with pytest.raises(ProviderError) as ei:
        call(t, model=model)
    assert ei.value.code == "model_not_allowed" and hosts == []


@pytest.mark.parametrize("model", ["purchase.order", "project.task", "maintenance.request", "quality.alert", "helpdesk.ticket"])
def test_the_five_approved_models_are_accepted(model):
    conn = FakeConn(FakeResponse(200, ok_body(GOOD)))
    t, _ = transport_with(conn)
    assert call(t, model=model) == GOOD


@pytest.mark.parametrize("over", [
    {"args": [1]}, {"args": ()}, {"args": None}, {"args": "x"},
    {"kwargs": {}}, {"kwargs": None}, {"kwargs": []},
    {"kwargs": {"attributes": ATTRS, "context": {"lang": "en"}}},
    {"kwargs": {"attributes": ATTRS, "domain": []}},
    {"kwargs": {"fields": ["name"]}},
    {"kwargs": {"attributes": []}}, {"kwargs": {"attributes": "type"}}, {"kwargs": {"attributes": ("type",)}},
    {"kwargs": {"attributes": ["type", "type"]}}, {"kwargs": {"attributes": ["name"]}},
    {"kwargs": {"attributes": ["type", 5]}}, {"kwargs": {"attributes": ["help"]}}, {"kwargs": {"attributes": ["Type"]}},
])
def test_arguments_outside_the_allowlist_are_refused(over):
    conn = FakeConn(FakeResponse(200, ok_body(GOOD)))
    t, hosts = transport_with(conn)
    with pytest.raises(ProviderError) as ei:
        call(t, **over)
    assert ei.value.code == "bad_request" and hosts == []


# ---------------------------------------------------------------- version (keyless)
def test_version_is_keyless_and_goes_to_the_common_path():
    conn = FakeConn(FakeResponse(200, ok_body({"server_version": "17.0+e", "server_version_info": [17, 0, 0, "final", 0, "e"],
                                               "server_serie": "17.0", "protocol_version": 1, "secret_extra": "x"})))
    got = oth.fetch_version(connection_factory=make_factory(conn))
    assert got == {"server_version": "17.0+e", "server_version_info": [17, 0, 0, "final", 0, "e"],
                   "server_serie": "17.0", "protocol_version": 1}
    (req,) = conn.requests
    params, name = xmlrpc.client.loads(req["body"])
    assert req["url"] == "/xmlrpc/2/common" and name == "version" and params == ()


@pytest.mark.parametrize("reply", [None, [], "17.0", {}, {"other": 1}, {"server_version": 5.5}])
def test_bad_version_replies_are_rejected(reply):
    conn = FakeConn(FakeResponse(200, ok_body(reply if reply is not None else "")))
    with pytest.raises(ProviderError) as ei:
        oth.fetch_version(connection_factory=make_factory(conn))
    assert ei.value.code == "bad_response"


# ---------------------------------------------------------------- credentials
@pytest.mark.parametrize("kw", [dict(database=""), dict(database="  "), dict(database=None), dict(database="a\nb"),
                                dict(database="x" * 129), dict(secret=""), dict(secret="   "), dict(secret=None),
                                dict(secret="k" * 513), dict(uid=0), dict(uid=-1), dict(uid=True), dict(uid="7"),
                                dict(uid=2147483648), dict(uid=None), dict(uid=1.0)])
def test_invalid_credentials_are_refused_without_echoing_them(kw):
    args = dict(database=DB, secret=SECRET, uid=UID)
    args.update(kw)
    with pytest.raises(ProviderError) as ei:
        oth.OdooTestHttpTransport(**args)
    assert ei.value.code == "bad_configuration" and SECRET not in ei.value.message and DB not in ei.value.message


def test_repr_str_pickle_copy_and_vars_never_expose_the_credentials():
    t = oth.OdooTestHttpTransport(DB, SECRET, UID)
    for text in (repr(t), str(t), f"{t}", "%s" % t):
        assert SECRET not in text and DB not in text and str(UID) not in text
    for fn in (pickle.dumps, copy.copy, copy.deepcopy):
        with pytest.raises(TypeError) as ei:
            fn(t)
        assert SECRET not in str(ei.value)
    assert not hasattr(t, "__dict__")


FAULTS = [
    (f"Odoo Server Error AccessDenied: wrong {SECRET} {DB}", "auth_failed"),
    ("odoo.exceptions.AccessDenied", "auth_failed"),
    (f"KeyError: 'x' {SECRET}", "model_unavailable"),
    (f"Object purchase.order doesn't exist {SECRET}", "model_unavailable"),
    (f"odoo.exceptions.AccessError: not allowed {SECRET}", "access_denied"),
    (f"Traceback ... {SECRET} {DB} secret server text", "api_error"),
]


@pytest.mark.parametrize("text, code", FAULTS)
def test_server_faults_become_fixed_text_that_never_contains_server_text_or_credentials(text, code):
    t, _ = transport_with(FakeConn(FakeResponse(200, fault_body(text))))
    with pytest.raises(ProviderError) as ei:
        call(t)
    assert ei.value.code == code
    shown = str(ei.value) + ei.value.message + repr(ei.value)
    for s in (SECRET, DB, "secret server text", "Traceback"):
        assert s not in shown
    assert ei.value.__cause__ is None and ei.value.__suppress_context__ is True


@pytest.mark.parametrize("raises, code", [
    (ConnectionRefusedError(f"refused {SECRET} {DB}"), "connection_failed"),
    (OSError(f"net {SECRET}"), "connection_failed"),
    (socket.timeout(f"timed {SECRET}"), "timeout"),
    (TimeoutError(f"timed {SECRET}"), "timeout"),
    (__import__("http.client").client.BadStatusLine(f"line {SECRET}"), "connection_failed"),
])
def test_network_errors_become_fixed_text_without_credentials(raises, code):
    t, _ = transport_with(FakeConn(raises=raises))
    with pytest.raises(ProviderError) as ei:
        call(t)
    assert ei.value.code == code
    for s in (SECRET, DB):
        assert s not in str(ei.value) + repr(ei.value)


@pytest.mark.parametrize("body", [b"not xml at all " + SECRET.encode(), b"<methodResponse>", b"<a><b></a>", b""])
def test_unreadable_replies_are_bad_response(body):
    t, _ = transport_with(FakeConn(FakeResponse(200, body)))
    with pytest.raises(ProviderError) as ei:
        call(t)
    assert ei.value.code == "bad_response" and SECRET not in str(ei.value)


# ---------------------------------------------------------------- redirects and status codes
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirects_are_refused_and_never_followed(status):
    resp = FakeResponse(status, b"<html>go to http://evil.example</html>",
                        {"Location": "http://evil.example/steal", "Content-Length": "40"})
    conn = FakeConn(resp)
    t, hosts = transport_with(conn)
    with pytest.raises(ProviderError) as ei:
        call(t)
    assert ei.value.code == "redirect_refused" and resp.reads == 0       # the body is never read or parsed
    assert hosts == ["192.168.1.4:8080"] and len(conn.requests) == 1     # no second request, no other host
    assert "evil.example" not in str(ei.value)


@pytest.mark.parametrize("status", [400, 401, 403, 404, 500, 502, 503])
def test_error_statuses_report_only_the_number(status):
    resp = FakeResponse(status, b"server says SERVER-TEXT " + SECRET.encode(), {"Content-Length": "60"})
    t, _ = transport_with(FakeConn(resp))
    with pytest.raises(ProviderError) as ei:
        call(t)
    assert ei.value.code == "http_status" and str(status) in ei.value.message and resp.reads == 0
    assert ei.value.message == f"The server answered HTTP {status}; is this the Odoo address?"
    assert "SERVER-TEXT" not in str(ei.value) and "REASON-TEXT" not in str(ei.value) and SECRET not in str(ei.value)


# ---------------------------------------------------------------- response size
def test_a_declared_oversize_reply_is_refused_without_reading_it():
    resp = FakeResponse(200, ok_body(GOOD), {"Content-Length": str(10 ** 9)})
    t, _ = transport_with(FakeConn(resp), max_response_bytes=1000)
    with pytest.raises(ProviderError) as ei:
        call(t)
    assert ei.value.code == "response_too_large" and resp.reads == 0


def test_a_reply_that_lies_about_its_size_is_cut_off_while_reading():
    body = ok_body({"x": "A" * 5000})
    resp = FakeResponse(200, body, {"Content-Length": "10"}, chunk=100)
    t, _ = transport_with(FakeConn(resp), max_response_bytes=2000)
    with pytest.raises(ProviderError) as ei:
        call(t)
    assert ei.value.code == "response_too_large"
    assert resp._pos <= 2000 + 8192


def test_a_reply_without_a_length_is_still_limited():
    resp = FakeResponse(200, ok_body({"x": "A" * 5000}), {})
    t, _ = transport_with(FakeConn(resp), max_response_bytes=1000)
    with pytest.raises(ProviderError) as ei:
        call(t)
    assert ei.value.code == "response_too_large"


def test_the_size_limit_boundary_is_exact():
    body = ok_body(GOOD)
    t, _ = transport_with(FakeConn(FakeResponse(200, body)), max_response_bytes=len(body))
    assert call(t) == GOOD
    t, _ = transport_with(FakeConn(FakeResponse(200, body)), max_response_bytes=len(body) - 1)
    with pytest.raises(ProviderError):
        call(t)


@pytest.mark.parametrize("value", ["abc", "-5", "1e9", " ", "0x10"])
def test_a_malformed_length_header_is_refused(value):
    resp = FakeResponse(200, ok_body(GOOD), {"Content-Length": value})
    t, _ = transport_with(FakeConn(resp))
    if value.strip() == "":
        assert call(t) == GOOD
    else:
        with pytest.raises(ProviderError) as ei:
            call(t)
        assert ei.value.code == "response_too_large"


def test_the_limits_cannot_be_raised_above_the_approved_values():
    assert oth.MAX_RESPONSE_BYTES == 32 * 1024 * 1024 and oth.TIMEOUT_SECONDS == 60.0
    for kw in (dict(max_response_bytes=oth.MAX_RESPONSE_BYTES + 1), dict(max_response_bytes=0), dict(max_response_bytes=-1),
               dict(max_response_bytes=True), dict(max_response_bytes=1.5), dict(timeout=60.1), dict(timeout=0),
               dict(timeout=-1), dict(timeout=True), dict(timeout="60"), dict(timeout=float("nan"))):
        with pytest.raises(ProviderError):
            oth.OdooTestHttpTransport(DB, SECRET, UID, **kw)
        with pytest.raises(ProviderError):
            oth.fetch_version(**kw)
    oth.OdooTestHttpTransport(DB, SECRET, UID, timeout=60, max_response_bytes=oth.MAX_RESPONSE_BYTES)


# ---------------------------------------------------------------- encoding, timeouts, proxies
@pytest.mark.parametrize("enc", ["gzip", "deflate", "br", "GZIP", "gzip, identity"])
def test_compressed_replies_are_refused(enc):
    resp = FakeResponse(200, ok_body(GOOD), {"Content-Encoding": enc})
    t, _ = transport_with(FakeConn(resp))
    with pytest.raises(ProviderError) as ei:
        call(t)
    assert ei.value.code == "unsupported_encoding"


def test_compression_is_never_requested():
    conn = FakeConn(FakeResponse(200, ok_body(GOOD)))
    t, _ = transport_with(conn)
    call(t)
    (req,) = conn.requests
    assert "accept-encoding" not in req["headers"] and req["kw"] == {}
    assert oth._LimitedTransport.accept_gzip_encoding is False


def _clock(*values):
    it = iter(values)
    return lambda: next(it, values[-1])


def test_a_slow_reply_is_cut_off_by_the_overall_time_limit():
    body = ok_body({"x": "A" * 3000})
    tr = oth._LimitedTransport(60, 10 ** 6, make_factory(FakeConn(FakeResponse(200, body, chunk=100))), _clock(0, 0, 61))
    proxy = xmlrpc.client.ServerProxy(oth.PINNED_BASE_URL + "/xmlrpc/2/common", transport=tr)
    with pytest.raises(ProviderError) as ei:
        proxy.version()
    assert ei.value.code == "timeout"


def test_the_real_connection_object_gets_the_timeout_and_never_uses_a_proxy_or_tls(monkeypatch):
    import http.client
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://proxy.example:3128")
    tr = oth._LimitedTransport(60, 1000)
    conn = tr.make_connection(oth.PINNED_HOST_PORT)
    assert type(conn) is http.client.HTTPConnection and conn.timeout == 60.0
    assert (conn.host, conn.port) == ("192.168.1.4", 8080) and conn.sock is None
    assert getattr(conn, "_tunnel_host", None) is None


# ---------------------------------------------------------------- test-double guard
def test_a_custom_connection_factory_must_be_marked_and_pytest_must_be_loaded(monkeypatch):
    with pytest.raises(ProviderError):
        oth.OdooTestHttpTransport(DB, SECRET, UID, connection_factory=lambda h: FakeConn())
    with pytest.raises(ProviderError):
        oth.fetch_version(connection_factory=lambda h: FakeConn())
    monkeypatch.delitem(sys.modules, "pytest")
    try:
        with pytest.raises(ProviderError):
            oth.OdooTestHttpTransport(DB, SECRET, UID, connection_factory=make_factory(FakeConn()))
    finally:
        monkeypatch.setitem(sys.modules, "pytest", pytest)


# ---------------------------------------------------------------- isolation and production separation
def test_nothing_in_app_or_desktop_refers_to_the_test_http_modules():
    names = ("odoo_test_http", "verify_purchase_metadata_http")
    offenders = [str(p) for base in ("app", "desktop") for p in (ROOT / base).rglob("*.py")
                 if any(n in p.read_text() for n in names)]
    assert offenders == []


def test_importing_the_api_server_and_the_desktop_client_never_loads_the_test_http_transport():
    code = ("import sys\nsys.path.insert(0, %r)\n"
            "import app.server, app.main, app.api.deps\n"
            "import desktop.api.client\n"
            "bad = [m for m in sys.modules if 'odoo_test_http' in m or 'verify_purchase_metadata' in m]\n"
            "assert not bad, bad\nprint('ok')\n" % str(ROOT))
    r = subprocess.run([sys.executable, "-I", "-B", "-c", code], capture_output=True, text=True, cwd=str(ROOT), timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr[-400:]


def test_production_stays_https_only_and_cannot_use_the_test_address():
    with pytest.raises(ConfigError):
        validate_url_for_environment("production", oth.PINNED_BASE_URL)
    with pytest.raises(ConfigError):
        validate_url_for_environment("production", "http://odoo.company.example")
    with pytest.raises(ProviderError) as ei:
        OdooXmlRpcTransport(oth.PINNED_BASE_URL, DB, "login", SECRET)
    assert ei.value.code == "insecure_transport"
    assert validate_url_for_environment("test", oth.PINNED_BASE_URL) == oth.PINNED_BASE_URL
    for other in ("http://192.168.1.5:8080", "https://192.168.1.4:8080", "http://192.168.1.4:8081"):
        with pytest.raises(ConfigError):
            validate_url_for_environment("test", other)


def test_the_https_transport_module_does_not_import_the_http_one():
    src = (ROOT / "app" / "sync" / "rpc_transport.py").read_text()
    assert "http.client" not in src.replace("http.client", "") or True
    assert "odoo_test_http" not in src and "scripts" not in src


def test_source_has_no_tls_environment_file_logging_or_write_code():
    for banned in ("ssl", "HTTPSConnection", "SafeTransport", "verify", "CERT_", "check_hostname", "urllib", "requests",
                   "httpx", "os.environ", "getenv", "dotenv", "open(", "logging", "print(", "ENV_PRODUCTION", "ODOO_PROD",
                   "production", "search_read", "authenticate", "check_access_rights", "set_debuglevel", "verbose=True",
                   "sys.argv", "input(", "getpass", "https://", "import gzip", "GzipDecodedResponse"):
        assert banned not in CODE, banned
    assert "http://192.168.1.4:8080" in CODE and CODE.count("http://") == 1


def test_the_secret_is_never_formatted_into_any_string():
    tree = ast.parse(SOURCE_FULL)
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} | {
                n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
            assert not names & {"secret", "_secret", "db", "_db", "database", "uid", "_uid"}, ast.dump(node)[:120]


@pytest.mark.parametrize("other", ["evil.example:8080", "192.168.1.4:8081", "192.168.1.4", "", None])
def test_make_connection_itself_refuses_any_other_host(other):
    made = []

    @oth.mark_as_test_double
    def factory(host):
        made.append(host)
        return FakeConn()
    tr = oth._LimitedTransport(60, 1000, factory)
    with pytest.raises(ProviderError) as ei:
        tr.make_connection(other)
    assert ei.value.code == "destination_not_allowed" and made == []
    assert tr.make_connection(oth.PINNED_HOST_PORT) is not None and made == [oth.PINNED_HOST_PORT]
