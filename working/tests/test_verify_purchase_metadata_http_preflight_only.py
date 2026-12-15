"""Tests for `--preflight-only` of scripts/verify_purchase_metadata_http.py.

STATIC and MOCKED only. Every connection is a fake object: no socket is opened and nothing contacts Odoo."""
import ast
import errno
import http.client
import importlib.util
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

SCRIPT = ROOT / "scripts" / "verify_purchase_metadata_http.py"
spec = importlib.util.spec_from_file_location("vph_preflight_only_under_test", SCRIPT)
vph = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vph)

ACK = "I ACCEPT PLAIN HTTP FOR TEST"
SECRET = "KEY-SECRET-98765"
VERSION = {"server_version": "17.0+e", "server_version_info": [17, 0, 0, "final", 0, "e"], "server_serie": "17.0",
           "protocol_version": 1}
SOURCE = SCRIPT.read_text()


def boom(name):
    def fn(*a, **k):
        raise AssertionError(f"{name} must never be called by --preflight-only")
    return fn


def run(args, answers, *, version_fn=None, require_tty=False):
    asked, calls, out, err = [], [], io.StringIO(), io.StringIO()
    answers = list(answers)

    def input_fn(prompt):
        asked.append(prompt)
        return answers.pop(0)

    def vfn():
        calls.append("version")
        return dict(VERSION)

    code = vph._run(args, input_fn=input_fn, getpass_fn=boom("getpass"), transport_factory=boom("transport_factory"),
                    version_fn=version_fn or vfn, out=out, err=err, require_tty=require_tty)
    return code, out.getvalue(), err.getvalue(), asked, calls


def good():
    return ["YES", ACK]


# ---------------------------------------------------------------- behaviour
def test_preflight_only_asks_two_confirmations_calls_version_once_and_exits(tmp_path):
    code, out, err, asked, calls = run(["--preflight-only"], good())
    assert code == 0, err
    assert calls == ["version"] and len(asked) == 2
    assert "YES" in asked[0] and ACK in asked[1]
    assert "Connection: SUCCESS" in out and "Odoo version reported: 17.0+e" in out and "server_serie: 17.0" in out
    assert "Preflight finished" in out and "no report was created" in out


def test_no_key_password_user_id_database_or_login_is_ever_requested(tmp_path):
    code, out, err, asked, calls = run(["--preflight-only"], good())
    text = " ".join(asked).lower()
    for word in ("key", "password", "user id", "uid", "database", "login", "address", "url", "number"):
        assert word not in text, word
    # getpass and the transport factory raise if touched (see run()); reaching here proves they were not called
    assert code == 0


def test_no_report_file_is_created_and_a_report_path_is_refused(tmp_path):
    before = sorted(p.name for p in tmp_path.iterdir())
    run(["--preflight-only"], good())
    assert sorted(p.name for p in tmp_path.iterdir()) == before == []
    target = tmp_path / "r.json"
    code, out, err, asked, calls = run(["--preflight-only", "--json-out", str(target)], [])
    assert code == 2 and not target.exists() and asked == [] and calls == []
    assert "never creates a report" in err
    existing = tmp_path / "e.json"
    existing.write_text("KEEP")
    assert run(["--preflight-only", "--json-out", str(existing)], [])[0] == 2 and existing.read_text() == "KEEP"


def test_combining_with_execute_changes_nothing(tmp_path):
    code, out, err, asked, calls = run(["--preflight-only", "--execute"], good())
    assert code == 0 and calls == ["version"] and len(asked) == 2


def test_the_plan_states_one_request_and_no_credentials():
    code, out, err, asked, calls = run(["--preflight-only"], ["no"])
    assert "1 in total" in out and "version()" in out and "NO credentials" in out and "PLAIN HTTP" in out
    assert "http://192.168.1.4:8080" in out and "2 in total" not in out and "fields_get" not in out.split("Nothing else")[0]


# ---------------------------------------------------------------- confirmation
@pytest.mark.parametrize("confirm", ["", "yes", "Y", "no", "YES!", " ", "YES YES"])
def test_without_YES_nothing_is_sent_and_the_phrase_is_not_asked(confirm):
    code, out, err, asked, calls = run(["--preflight-only"], [confirm])
    assert code == 1 and calls == [] and len(asked) == 1


@pytest.mark.parametrize("phrase", ["", "yes", "i accept plain http for test", "I ACCEPT PLAIN HTTP", "I ACCEPT PLAIN HTTP FOR TEST.",
                                    "I ACCEPT PLAIN HTTP FOR PRODUCTION", "TEST", "YES", "I  ACCEPT PLAIN HTTP FOR TEST"])
def test_a_wrong_acknowledgment_prevents_any_call(phrase):
    code, out, err, asked, calls = run(["--preflight-only"], ["YES", phrase])
    assert code == 1 and calls == [] and "Connection:" not in out + err


def test_confirmations_cannot_be_pre_answered_by_options():
    for extra in (["--yes"], ["--accept"], ["--ack", ACK], ["--i-accept-plain-http"], ["--url", "http://x"],
                  ["--uid", "5"], ["--db", "d"], ["--key", "k"], ["--password", "p"]):
        code, out, err, asked, calls = run(["--preflight-only"] + extra, good())
        assert code == 2 and calls == [] and asked == []


def test_a_non_interactive_terminal_is_refused_before_any_prompt():
    code, out, err, asked, calls = run(["--preflight-only"], good(), require_tty=True)   # pytest stdin is not a tty
    assert code == 1 and asked == [] and calls == [] and "interactive terminal" in err


def test_a_dry_run_is_still_the_default_without_the_flag():
    code, out, err, asked, calls = run([], [])
    assert code == 0 and asked == [] and calls == [] and "Dry run" in out and "2 in total" in out


# ---------------------------------------------------------------- failures
@pytest.mark.parametrize("exc", [ProviderError("connection_failed", "The Odoo server could not be reached."),
                                 ProviderError("timeout", "The Odoo request timed out."),
                                 ProviderError("redirect_refused", "The server answered with a redirect. Redirects are never followed."),
                                 ProviderError("response_too_large", "The reply is larger than the 32 MB limit."),
                                 ProviderError("http_status", "The server answered HTTP 502; is this the Odoo address?"),
                                 RuntimeError(f"boom {SECRET} http://evil.example"), ValueError(SECRET)])
def test_failures_are_reported_safely_with_fixed_text(exc):
    def failing():
        raise exc
    code, out, err, asked, calls = run(["--preflight-only"], good(), version_fn=failing)
    assert code == 1 and "Connection: FAILED" in err and "Connection: SUCCESS" not in out
    assert SECRET not in out + err and "evil.example" not in out + err
    if isinstance(exc, ProviderError):
        assert exc.code in err and exc.message in err
    else:
        assert "unexpected" in err and type(exc).__name__ in err


def test_a_non_17_version_is_flagged_and_a_missing_version_key_is_handled():
    code, out, err, asked, calls = run(["--preflight-only"], good(), version_fn=lambda: {"server_version": "16.0"})
    assert code == 0 and "not an Odoo 17 version string" in out
    code, out, err, asked, calls = run(["--preflight-only"], good(), version_fn=lambda: {"protocol_version": 1})
    assert code == 0 and "(not returned)" in out and "not an Odoo 17" in out


# ---------------------------------------------------------------- end to end through the REAL transport with a fake connection
class Resp:
    status = 200

    def __init__(self, body):
        self._b, self._p = body, 0

    def getheader(self, name, default=None):
        return default

    def read(self, n=-1):
        d = self._b[self._p:self._p + n]
        self._p += len(d)
        return d


class Conn:
    def __init__(self, exc=None, status=200, body=None):
        self.exc, self.status, self.body = exc, status, body
        self.log, self.cur, self.responses = [], None, 0

    def putrequest(self, m, u, **k):
        self.cur = {"url": u, "body": None}
        self.log.append(self.cur)

    def putheader(self, k, v):
        pass

    def endheaders(self, body=None, **k):
        self.cur["body"] = body

    def getresponse(self):
        self.responses += 1
        if self.exc is not None:
            raise self.exc
        r = Resp(self.body if self.body is not None else xmlrpc.client.dumps((VERSION,), methodresponse=True).encode())
        r.status = self.status
        return r

    def close(self):
        pass


def end_to_end(conn, hosts=None):
    @oth.mark_as_test_double
    def factory(host):
        if hosts is not None:
            hosts.append(host)
        return conn
    return run(["--preflight-only"], good(), version_fn=lambda: oth.fetch_version(connection_factory=factory))


def test_only_common_version_is_called_with_no_arguments_and_no_credentials():
    conn, hosts = Conn(), []
    code, out, err, asked, calls = end_to_end(conn, hosts)
    assert code == 0, err
    assert hosts == ["192.168.1.4:8080"] and len(conn.log) == 1
    (req,) = conn.log
    params, name = xmlrpc.client.loads(req["body"])
    assert req["url"] == "/xmlrpc/2/common" and name == "version" and params == ()
    assert "Odoo version reported: 17.0+e" in out


def test_no_fields_get_search_read_or_authenticate_can_occur():
    conn = Conn()
    end_to_end(conn)
    names = {xmlrpc.client.loads(r["body"])[1] for r in conn.log}
    assert names == {"version"}
    assert not names & {"fields_get", "search_read", "authenticate", "execute_kw", "search", "read"}
    assert all(r["url"] == "/xmlrpc/2/common" for r in conn.log)


@pytest.mark.parametrize("exc", [http.client.RemoteDisconnected("x"), ConnectionResetError(errno.ECONNRESET, "r"),
                                 ConnectionAbortedError(errno.ECONNABORTED, "a"), BrokenPipeError(errno.EPIPE, "p"),
                                 ConnectionRefusedError(errno.ECONNREFUSED, "f"), TimeoutError("t"), socket.timeout("t"),
                                 http.client.BadStatusLine("x"), OSError(errno.EHOSTUNREACH, "h")])
def test_network_failures_make_exactly_one_attempt_and_fail_safely(exc):
    conn = Conn(exc=exc)
    code, out, err, asked, calls = end_to_end(conn)
    assert code == 1 and conn.responses == 1 and len(conn.log) == 1       # the one-attempt override is intact
    assert "Connection: FAILED" in err and "Connection: SUCCESS" not in out


@pytest.mark.parametrize("status, code_", [(301, "redirect_refused"), (302, "redirect_refused"), (307, "redirect_refused"),
                                           (308, "redirect_refused"), (500, "http_status"), (404, "http_status")])
def test_redirects_and_error_statuses_are_refused_without_following(status, code_):
    conn = Conn(status=status)
    code, out, err, asked, calls = end_to_end(conn)
    assert code == 1 and code_ in err and len(conn.log) == 1


def test_an_oversize_or_unreadable_reply_is_refused():
    conn = Conn(body=b"x" * 10)
    code, out, err, asked, calls = end_to_end(conn)
    assert code == 1 and "bad_response" in err
    big = (b"<?xml version='1.0'?><methodResponse><params><param><value><string>" + b"A" * (33 * 1024 * 1024)
           + b"</string></value></param></params></methodResponse>")
    code, out, err, asked, calls = end_to_end(Conn(body=big))
    assert code == 1 and "response_too_large" in err


def test_the_limits_and_the_retry_guard_are_unchanged():
    assert oth.TIMEOUT_SECONDS == 60.0 and oth.MAX_RESPONSE_BYTES == 32 * 1024 * 1024
    assert "request" in vars(oth._LimitedTransport) and oth._LimitedTransport.request is not xmlrpc.client.Transport.request
    assert oth.PINNED_BASE_URL == "http://192.168.1.4:8080" == vph.PINNED_BASE_URL
    assert oth.ALLOWED_METHODS == frozenset({"fields_get"})


# ---------------------------------------------------------------- static
def _preflight_function():
    tree = ast.parse(SOURCE)
    return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_run_preflight_only")


def test_the_preflight_function_cannot_reach_the_key_prompt_transport_report_or_methods():
    fn = _preflight_function()
    names = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute)}
    assert [a.arg for a in fn.args.args] == ["input_fn", "version_fn", "out", "err", "require_tty"]
    for forbidden in ("getpass_fn", "getpass", "transport_factory", "OdooTestHttpTransport", "PendingReport", "report",
                      "args", "json_out", "uid", "db", "secret", "analyse", "render", "parse_uid", "call", "fetch_version",
                      "os", "environ", "open"):
        assert forbidden not in names, forbidden
    strings = " ".join(n.value for n in ast.walk(fn) if isinstance(n, ast.Constant) and isinstance(n.value, str))
    for word in ("fields_get", "search_read", "authenticate", "getenv", "environ"):
        assert word not in strings.replace("no field definitions", ""), word
    for call in (n for n in ast.walk(fn) if isinstance(n, ast.Call)):
        if isinstance(call.func, ast.Name) and call.func.id == "version_fn":
            assert call.args == [] and call.keywords == []


def test_the_flag_is_dispatched_before_any_other_option_is_acted_on():
    tree = ast.parse(SOURCE)
    run_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_run")
    src_lines = [ast.get_source_segment(SOURCE, st) for st in run_fn.body]
    idx_pre = next(i for i, t in enumerate(src_lines) if t.startswith("if args.preflight_only:"))
    idx_json = next(i for i, t in enumerate(src_lines) if t.startswith("if args.json_out is not None:"))
    idx_dry = next(i for i, t in enumerate(src_lines) if t.startswith("if not args.execute:"))
    assert idx_pre < idx_json < idx_dry


def test_run_signature_and_pinned_url_are_unchanged():
    import inspect
    assert list(inspect.signature(vph._run).parameters)[1:] == [
        "input_fn", "getpass_fn", "transport_factory", "version_fn", "out", "err", "require_tty"]
    assert "http://" not in SOURCE.split('"""', 2)[2].replace("http://192.168.1.4:8080", "")


def test_the_script_still_reads_no_environment_or_files_and_logs_nothing():
    for banned in ("os.environ", "environ.get", "getenv", "dotenv", ".env", "sys.argv", " open(", "logging", "traceback"):
        assert banned not in SOURCE.split('"""', 2)[2], banned
