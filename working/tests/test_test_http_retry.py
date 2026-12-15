"""One attempt per request: a failed first attempt must NEVER cause a second request (which would send the API
key in clear text again). STATIC and MOCKED only: no socket is opened, nothing contacts Odoo."""
import ast
import errno
import http.client
import io
import socket
import sys
import xmlrpc.client
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import odoo_test_http as oth  # noqa: E402

from app.sync.provider import ProviderError  # noqa: E402

KEY = "KEY-SECRET-98765"
DB = "db_secret_name"
UID = 987654
ATTRS = ["string", "type", "readonly", "required", "relation", "selection", "store", "searchable", "sortable"]
OK_BODY = xmlrpc.client.dumps(({"name": {"type": "char"}},), methodresponse=True).encode()
VERSION_BODY = xmlrpc.client.dumps(({"server_version": "17.0"},), methodresponse=True).encode()

# Every failure for which http.client / xmlrpc.client would normally send the request a second time ...
RETRIED_BY_THE_STANDARD_LIBRARY = [
    http.client.RemoteDisconnected("Remote end closed connection without response"),
    ConnectionResetError(errno.ECONNRESET, "Connection reset by peer"),
    ConnectionAbortedError(errno.ECONNABORTED, "Software caused connection abort"),
    BrokenPipeError(errno.EPIPE, "Broken pipe"),
    OSError(errno.ECONNRESET, "reset"), OSError(errno.ECONNABORTED, "abort"), OSError(errno.EPIPE, "pipe"),
]
# ... and the failures it never retried; they must also stay at one attempt.
NEVER_RETRIED = [ConnectionRefusedError(errno.ECONNREFUSED, "refused"), TimeoutError("t"), socket.timeout("t"),
                 http.client.BadStatusLine("x"), http.client.IncompleteRead(b"x"), OSError(errno.EHOSTUNREACH, "h")]
ALL_FAILURES = RETRIED_BY_THE_STANDARD_LIBRARY + NEVER_RETRIED


class Resp:
    def __init__(self, body, read_raises=None):
        self.status, self._b, self._p, self._rr = 200, body, 0, read_raises

    def getheader(self, name, default=None):
        return default

    def read(self, n=-1):
        if self._rr is not None:
            raise self._rr
        d = self._b[self._p:self._p + n]
        self._p += len(d)
        return d


class FailThenSucceedConn:
    """The FIRST attempt fails at `stage`; any later attempt would succeed. If a transport retried, the call would
    SUCCEED and a second key-bearing request would be recorded. The tests demand neither."""

    def __init__(self, exc, stage, body=OK_BODY):
        self.exc, self.stage, self.body = exc, stage, body
        self.attempts, self.log, self.cur = 0, [], None

    def putrequest(self, method, url, **kw):
        self.attempts += 1
        self.cur = {"url": url, "body": None}
        self.log.append(self.cur)
        if self.stage == "putrequest" and self.attempts == 1:
            raise self.exc

    def putheader(self, k, v):
        pass

    def endheaders(self, body=None, **kw):
        self.cur["body"] = body
        if self.stage == "send" and self.attempts == 1:
            raise self.exc

    def getresponse(self):
        if self.stage == "getresponse" and self.attempts == 1:
            raise self.exc
        return Resp(self.body, self.exc if (self.stage == "read" and self.attempts == 1) else None)

    def close(self):
        pass

    def key_requests(self):
        return sum(1 for r in self.log if r["body"] and KEY.encode() in r["body"])


def factory_for(conn, hosts=None):
    @oth.mark_as_test_double
    def factory(host):
        if hosts is not None:
            hosts.append(host)
        return conn
    return factory


def fields_get(conn, hosts=None):
    t = oth.OdooTestHttpTransport(DB, KEY, UID, connection_factory=factory_for(conn, hosts))
    return t.call("purchase.order", "fields_get", [], {"attributes": list(ATTRS)})


# ---------------------------------------------------------------- the guarantee
@pytest.mark.parametrize("stage", ["putrequest", "send", "getresponse", "read"])
@pytest.mark.parametrize("exc", ALL_FAILURES, ids=lambda e: type(e).__name__ + str(getattr(e, "errno", "")))
def test_a_failed_first_attempt_never_sends_a_second_request(exc, stage):
    conn = FailThenSucceedConn(exc, stage)
    with pytest.raises(ProviderError) as ei:      # a retry would have SUCCEEDED, so an error proves there was none
        fields_get(conn)
    assert conn.attempts == 1, f"{stage}: the request was attempted {conn.attempts} times"
    assert conn.key_requests() <= 1
    assert KEY not in str(ei.value) + repr(ei.value) and DB not in str(ei.value)
    assert ei.value.code in ("connection_failed", "timeout", "bad_response")


@pytest.mark.parametrize("exc", RETRIED_BY_THE_STANDARD_LIBRARY, ids=lambda e: type(e).__name__ + str(getattr(e, "errno", "")))
def test_the_connection_is_requested_once_and_the_error_is_fixed_text(exc):
    hosts = []
    conn = FailThenSucceedConn(exc, "getresponse")
    with pytest.raises(ProviderError) as ei:
        fields_get(conn, hosts)
    assert hosts == ["192.168.1.4:8080"]
    assert ei.value.code == "connection_failed" and ei.value.message == "The Odoo server could not be reached."


@pytest.mark.parametrize("exc", RETRIED_BY_THE_STANDARD_LIBRARY, ids=lambda e: type(e).__name__ + str(getattr(e, "errno", "")))
@pytest.mark.parametrize("stage", ["getresponse", "send"])
def test_the_keyless_version_request_is_also_attempted_once(exc, stage):
    conn = FailThenSucceedConn(exc, stage, VERSION_BODY)
    with pytest.raises(ProviderError):
        oth.fetch_version(connection_factory=factory_for(conn))
    assert conn.attempts == 1


def test_without_a_failure_there_is_exactly_one_request():
    conn = FailThenSucceedConn(None, "none")
    assert fields_get(conn) == {"name": {"type": "char"}}
    assert conn.attempts == 1 and conn.key_requests() == 1


def test_a_second_call_by_the_owner_is_a_new_independent_attempt():
    """Rerunning is the owner's decision: a new call after a failure is a new request, never an automatic one."""
    conn = FailThenSucceedConn(ConnectionResetError(errno.ECONNRESET, "r"), "getresponse")
    t = oth.OdooTestHttpTransport(DB, KEY, UID, connection_factory=factory_for(conn))
    with pytest.raises(ProviderError):
        t.call("purchase.order", "fields_get", [], {"attributes": list(ATTRS)})
    assert conn.attempts == 1
    assert t.call("purchase.order", "fields_get", [], {"attributes": list(ATTRS)}) == {"name": {"type": "char"}}
    assert conn.attempts == 2


def test_error_statuses_redirects_and_oversize_replies_are_also_single_attempts():
    class Status(FailThenSucceedConn):
        def getresponse(self):
            r = Resp(OK_BODY)
            r.status = self.exc
            return r
    for status in (301, 302, 500, 502, 503):
        conn = Status(status, "none")
        with pytest.raises(ProviderError):
            fields_get(conn)
        assert conn.attempts == 1
    conn = FailThenSucceedConn(None, "none")
    t = oth.OdooTestHttpTransport(DB, KEY, UID, max_response_bytes=10, connection_factory=factory_for(conn))
    with pytest.raises(ProviderError) as ei:
        t.call("purchase.order", "fields_get", [], {"attributes": list(ATTRS)})
    assert ei.value.code == "response_too_large" and conn.attempts == 1


# ---------------------------------------------------------------- the override itself
def test_request_is_overridden_and_is_not_the_standard_library_method():
    assert "request" in vars(oth._LimitedTransport)
    assert oth._LimitedTransport.request is not xmlrpc.client.Transport.request


def test_the_override_is_a_single_call_to_single_request_with_no_loop_try_or_super():
    tree = ast.parse((ROOT / "scripts" / "odoo_test_http.py").read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "_LimitedTransport")
    fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "request")
    body = [n for n in fn.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))]
    assert len(body) == 1 and isinstance(body[0], ast.Return)
    banned = (ast.For, ast.While, ast.Try, ast.ExceptHandler, ast.If, ast.IfExp, ast.Lambda, ast.ListComp, ast.GeneratorExp)
    assert not [n for n in ast.walk(fn) if isinstance(n, banned)]
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)]
    assert len(calls) == 1 and calls[0].func.attr == "single_request" and calls[0].func.value.id == "self"
    assert not [n for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id == "super"]


def test_the_standard_retry_is_demonstrably_present_in_the_library_so_the_override_matters(monkeypatch):
    """Documents WHY the override exists: the unmodified base class does retry (two attempts, key sent twice)."""
    conn = FailThenSucceedConn(ConnectionResetError(errno.ECONNRESET, "r"), "getresponse")

    class Plain(oth._LimitedTransport):
        request = xmlrpc.client.Transport.request
    tr = Plain(60, 1000, factory_for(conn))
    proxy = xmlrpc.client.ServerProxy(oth.PINNED_BASE_URL + "/xmlrpc/2/object", transport=tr)
    proxy.execute_kw(DB, UID, KEY, "purchase.order", "fields_get", [], {"attributes": ["type"]})
    assert conn.attempts == 2 and conn.key_requests() == 2


# ---------------------------------------------------------------- other protections still enforced through request()
def test_request_still_refuses_any_other_host_and_path_before_a_connection():
    made = []

    @oth.mark_as_test_double
    def factory(host):
        made.append(host)
        return FailThenSucceedConn(None, "none")
    tr = oth._LimitedTransport(60, 1000, factory)
    for host, path in (("evil.example:8080", "/xmlrpc/2/object"), ("192.168.1.4:8081", "/xmlrpc/2/object"),
                       ("192.168.1.4:8080", "/web/session/authenticate")):
        with pytest.raises(ProviderError) as ei:
            tr.request(host, path, b"<x/>")
        assert ei.value.code == "destination_not_allowed"
    assert made == []


def test_all_limits_and_modes_are_unchanged():
    assert oth.TIMEOUT_SECONDS == 60.0 and oth.MAX_RESPONSE_BYTES == 32 * 1024 * 1024
    assert oth.ALLOWED_METHODS == frozenset({"fields_get"}) and oth.PINNED_BASE_URL == "http://192.168.1.4:8080"
    assert oth._LimitedTransport.accept_gzip_encoding is False
    with pytest.raises(ProviderError):
        oth.OdooTestHttpTransport(DB, KEY, UID, timeout=61)


# ---------------------------------------------------------------- end to end through the script
def test_the_script_sends_the_key_at_most_once_when_the_first_attempt_fails(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("vph_retry", ROOT / "scripts" / "verify_purchase_metadata_http.py")
    vph = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vph)
    conn = FailThenSucceedConn(ConnectionResetError(errno.ECONNRESET, f"reset {KEY} {DB}"), "getresponse")
    answers = iter([DB, str(UID), "YES", "I ACCEPT PLAIN HTTP FOR TEST"])
    out, err = io.StringIO(), io.StringIO()
    code = vph._run(["--execute", "--json-out", str(tmp_path / "r.json")], input_fn=lambda p: next(answers),
                    getpass_fn=lambda p: KEY, out=out, err=err, require_tty=False,
                    transport_factory=lambda d, s, u: oth.OdooTestHttpTransport(d, s, u, connection_factory=factory_for(conn)),
                    version_fn=lambda: {"server_version": "17.0"})
    assert code == 1 and conn.attempts == 1 and conn.key_requests() == 1
    assert not (tmp_path / "r.json").exists()
    for s in (KEY, DB, str(UID)):
        assert s not in out.getvalue() + err.getvalue()
