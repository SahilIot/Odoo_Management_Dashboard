"""Tests for scripts/verify_purchase_metadata_http.py (TEST-only, plain HTTP, version + fields_get).

STATIC and MOCKED only: every connection is a fake, no socket is opened, nothing contacts Odoo."""
import ast
import importlib.util
import io
import stat
import sys
import tokenize
import xmlrpc.client
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import odoo_test_http as oth  # noqa: E402

from app.sync.provider import ProviderError  # noqa: E402

SCRIPT = ROOT / "scripts" / "verify_purchase_metadata_http.py"
spec = importlib.util.spec_from_file_location("verify_purchase_metadata_http_under_test", SCRIPT)
vph = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vph)

KEY = "KEY-SECRET-98765"
DB = "db_secret_name"
UID = "987654"
SOURCE_FULL = SCRIPT.read_text()
ACK = "I ACCEPT PLAIN HTTP FOR TEST"
VERSION = {"server_version": "17.0+e", "server_version_info": [17, 0, 0, "final", 0, "e"], "server_serie": "17.0",
           "protocol_version": 1}


def _code_only(text):
    tree = ast.parse(text)
    doc = ast.get_docstring(tree, clean=False)
    if doc is not None:
        text = text.replace(doc, "", 1)
    kept = [t for t in tokenize.generate_tokens(io.StringIO(text).readline) if t.type != tokenize.COMMENT]
    return tokenize.untokenize(kept)


CODE = _code_only(SOURCE_FULL)


def good_reply():
    f = lambda t, **k: {"string": "x", "type": t, "readonly": False, "required": False, "store": True,  # noqa: E731
                        "searchable": True, "sortable": True, **k}
    return {"name": f("char"), "partner_id": f("many2one", relation="res.partner"), "date_order": f("datetime"),
            "user_id": f("many2one", relation="res.users"),
            "state": f("selection", selection=[["draft", "RFQ"], ["sent", "Sent"], ["to approve", "TA"],
                                               ["purchase", "PO"], ["done", "Locked"], ["cancel", "Cancelled"]]),
            "amount_total": f("monetary"), "currency_id": f("many2one", relation="res.currency"),
            "write_date": f("datetime")}


class Recorder:
    def __init__(self):
        self.events = []


class FakeTransport:
    def __init__(self, rec, reply, db, secret, uid, raises=None):
        self.rec, self.reply, self.raises = rec, reply, raises
        rec.events.append(("transport", db, secret, uid))

    def call(self, model, method, args, kwargs):
        self.rec.events.append(("call", model, method, args, kwargs))
        if self.raises is not None:
            raise self.raises
        return self.reply

    def __repr__(self):
        return "FakeTransport"


def run(args, answers, *, reply=None, key=KEY, version_fn=None, raises=None, tmp=None, gp=None):
    rec, out, err = Recorder(), io.StringIO(), io.StringIO()
    answers, asked = list(answers), []

    def input_fn(prompt):
        asked.append(prompt)
        rec.events.append(("input",))
        return answers.pop(0)

    def getpass_fn(prompt):
        asked.append(prompt)
        rec.events.append(("key", tmp is not None and (tmp / "r.json").exists()))
        return key

    def vfn():
        rec.events.append(("version", tmp is not None and (tmp / "r.json").exists()))
        return dict(VERSION)

    code = vph._run(args, input_fn=input_fn, getpass_fn=gp or getpass_fn, out=out, err=err, require_tty=False,
                    transport_factory=lambda d, s, u: FakeTransport(rec, good_reply() if reply is None else reply, d, s, u, raises),
                    version_fn=version_fn or vfn)
    return code, out.getvalue(), err.getvalue(), rec.events, asked


def good_answers():
    return [DB, UID, "YES", ACK]


def execute(tmp, answers=None, **kw):
    return run(["--execute", "--json-out", str(tmp / "r.json")], good_answers() if answers is None else answers, tmp=tmp, **kw)


# ---------------- dry run and usage ----------------
def test_default_is_a_dry_run_with_no_prompts_and_no_requests(tmp_path):
    code, out, err, events, asked = run([], [], tmp=tmp_path)
    assert code == 0 and events == [] and asked == []
    assert "http://192.168.1.4:8080" in out and "PLAIN HTTP" in out and "Dry run" in out and "2 in total" in out
    assert "fields_get" in out and "version()" in out


def test_dry_run_with_a_report_path_creates_nothing(tmp_path):
    code, *_ = run(["--json-out", str(tmp_path / "r.json")], [], tmp=tmp_path)
    assert code == 0 and not (tmp_path / "r.json").exists()


def test_execute_requires_a_report_path_and_unknown_options_are_usage_errors(tmp_path):
    code, out, err, events, asked = run(["--execute"], [], tmp=tmp_path)
    assert code == 2 and events == [] and asked == []
    assert run(["--url", "http://x"], [], tmp=tmp_path)[0] == 2
    assert run(["--password", "x"], [], tmp=tmp_path)[0] == 2
    assert run(["--key", "x"], [], tmp=tmp_path)[0] == 2


# ---------------- acknowledgment and confirmation ----------------
@pytest.mark.parametrize("phrase", ["", "yes", "i accept plain http for test", "I ACCEPT PLAIN HTTP", "I ACCEPT PLAIN HTTP FOR TEST.",
                                    "I ACCEPT PLAIN HTTP FOR PRODUCTION", "TEST", "YES", "I  ACCEPT PLAIN HTTP FOR TEST"])
def test_a_wrong_acknowledgment_sends_nothing_and_asks_for_no_key(tmp_path, phrase):
    code, out, err, events, asked = execute(tmp_path, [DB, UID, "YES", phrase])
    assert code == 1 and not any(e[0] in ("version", "key", "transport", "call") for e in events)
    assert not (tmp_path / "r.json").exists()


@pytest.mark.parametrize("confirm", ["", "yes", "Y", "no", "YES!"])
def test_without_YES_nothing_happens_and_the_phrase_is_not_even_asked(tmp_path, confirm):
    code, out, err, events, asked = execute(tmp_path, [DB, UID, confirm])
    assert code == 1 and not any(e[0] in ("version", "key", "transport", "call") for e in events)
    assert all("I ACCEPT" not in a for a in asked[:3])


def test_the_acknowledgment_is_asked_on_every_run_and_cannot_be_pre_answered(tmp_path):
    assert "environ" not in CODE.replace("environment", "") and "sys.argv" not in CODE
    for arg in (["--yes"], ["--accept"], ["--i-accept-plain-http"], ["--ack", ACK]):
        assert run(["--execute", "--json-out", str(tmp_path / "r.json")] + arg, [], tmp=tmp_path)[0] == 2


# ---------------- order of events ----------------
def test_exact_order_inputs_then_keyless_version_then_report_then_key_then_one_fields_get(tmp_path):
    code, out, err, events, asked = execute(tmp_path)
    assert code == 0, err
    kinds = [e[0] for e in events]
    assert kinds == ["input"] * 4 + ["version", "key", "transport", "call"]
    assert events[4] == ("version", False)      # the report file does not exist yet
    assert events[5] == ("key", True)           # but it exists before the key is requested
    assert events[6] == ("transport", DB, KEY, int(UID))
    assert events[7] == ("call", "purchase.order", "fields_get", [], {"attributes": [
        "string", "type", "readonly", "required", "relation", "selection", "store", "searchable", "sortable"]})


def test_no_login_no_address_and_no_password_are_ever_asked_for(tmp_path):
    code, out, err, events, asked = execute(tmp_path)
    text = " | ".join(asked).lower()
    assert "login" not in text and "address" not in text and "url" not in text
    assert "not the password" in asked[-1].lower() and "hidden" in asked[-1].lower()
    assert len(asked) == 5


def test_the_destination_cannot_be_chosen():
    assert vph.PINNED_BASE_URL == "http://192.168.1.4:8080" == oth.PINNED_BASE_URL
    import inspect
    assert "url" not in " ".join(inspect.signature(vph._run).parameters)
    assert list(inspect.signature(vph._run).parameters)[1:] == [
        "input_fn", "getpass_fn", "transport_factory", "version_fn", "out", "err", "require_tty"]


# ---------------- user id ----------------
@pytest.mark.parametrize("raw, ok", [("7", 7), (" 42 ", 42), ("2147483647", 2147483647), ("", None), ("0", None),
                                     ("007", None), ("-1", None), ("+1", None), ("1.5", None), ("1e3", None),
                                     ("2147483648", None), ("12345678901", None), ("٣", None), ("1 2", None), ("abc", None)])
def test_parse_uid(raw, ok):
    value, problem = vph.parse_uid(raw)
    assert value == ok and (problem is None) == (ok is not None)


def test_three_bad_user_ids_stop_before_anything_is_sent(tmp_path):
    code, out, err, events, asked = execute(tmp_path, [DB, "x", "0", "-4"])
    assert code == 1 and not any(e[0] in ("version", "key", "transport", "call") for e in events)
    assert not (tmp_path / "r.json").exists()


def test_a_missing_database_name_stops(tmp_path):
    code, out, err, events, asked = execute(tmp_path, [""])
    assert code == 1 and [e[0] for e in events] == ["input"]


# ---------------- keyless preflight ----------------
@pytest.mark.parametrize("exc", [ProviderError("connection_failed", "The Odoo server could not be reached."),
                                 ProviderError("redirect_refused", "The server answered with a redirect. Redirects are never followed."),
                                 RuntimeError(f"boom {KEY} {DB}")])
def test_a_failed_preflight_stops_before_report_and_key(tmp_path, exc):
    def failing():
        raise exc
    code, out, err, events, asked = execute(tmp_path, version_fn=failing)
    assert code == 1 and not any(e[0] in ("key", "transport", "call") for e in events)
    assert not (tmp_path / "r.json").exists() and "no API key was requested" in err
    for s in (KEY, DB, UID):
        assert s not in out + err


# ---------------- success path and report ----------------
def test_report_is_owner_only_exclusive_and_says_plain_http(tmp_path):
    code, out, err, events, asked = execute(tmp_path)
    p = tmp_path / "r.json"
    assert code == 0 and stat.S_IMODE(p.stat().st_mode) == 0o600
    text = p.read_text()
    assert '"encrypted": false' in text and '"scheme": "http"' in text and "plain HTTP" in text
    assert '"requests_sent": 2' in text and '"server_version": {' in text and "answered over plain HTTP" in text
    assert "verified HTTPS" not in text
    assert "PLAIN HTTP, not encrypted" in out and "Revoke the API key" in out


def test_the_key_database_name_and_user_id_never_appear_anywhere(tmp_path):
    code, out, err, events, asked = execute(tmp_path)
    blob = out + err + (tmp_path / "r.json").read_text()
    for s in (KEY, DB, UID):
        assert s not in blob


def test_existing_report_files_and_links_are_never_overwritten_or_followed(tmp_path):
    existing = tmp_path / "r.json"
    existing.write_text("KEEP")
    code, out, err, events, asked = execute(tmp_path)
    assert code == 1 and existing.read_text() == "KEEP" and events == []
    existing.unlink()
    target = tmp_path / "t.txt"
    target.write_text("KEEP")
    existing.symlink_to(target)
    code, *_ = execute(tmp_path)
    assert code == 1 and target.read_text() == "KEEP"


@pytest.mark.parametrize("exc", [ProviderError("auth_failed", "Odoo did not accept the database, user id or API key."),
                                 ProviderError("response_too_large", "The reply is larger than the 32 MB limit."),
                                 ProviderError("timeout", "The Odoo request timed out."),
                                 RuntimeError(f"boom {KEY} {DB} {UID}"), ValueError(KEY)])
def test_transport_failures_print_fixed_text_and_leave_no_report(tmp_path, exc):
    code, out, err, events, asked = execute(tmp_path, raises=exc)
    assert code == 1 and not (tmp_path / "r.json").exists()
    for s in (KEY, DB, UID):
        assert s not in out + err


def test_hidden_input_unavailable_stops_without_echo(tmp_path):
    import getpass
    import warnings as w

    def gp(prompt):
        w.warn("no tty", getpass.GetPassWarning)
        return KEY
    code, out, err, events, asked = execute(tmp_path, gp=gp)
    assert code == 1 and not (tmp_path / "r.json").exists() and not any(e[0] in ("transport", "call") for e in events)
    assert KEY not in err


def test_unavailable_attributes_give_exit_code_3(tmp_path):
    reply = good_reply()
    for spec_ in reply.values():
        spec_.pop("sortable")
    code, out, err, events, asked = execute(tmp_path, reply=reply)
    assert code == 3 and "UNAVAILABLE (not verified): sortable" in out


# ---------------- end to end through the REAL transport with a fake connection ----------------
class _Resp:
    def __init__(self, body):
        self.status, self._b, self._p = 200, body, 0

    def getheader(self, name, default=None):
        return default

    def read(self, n=-1):
        d = self._b[self._p:self._p + n]
        self._p += len(d)
        return d


class _Conn:
    def __init__(self, log):
        self.log, self.cur = log, None

    def putrequest(self, m, u, **k):
        self.cur = {"url": u, "headers": {}, "body": None}
        self.log.append(self.cur)

    def putheader(self, k, v):
        self.cur["headers"][k.lower()] = v

    def endheaders(self, body=None, **k):
        self.cur["body"] = body

    def getresponse(self):
        loaded, name = xmlrpc.client.loads(self.cur["body"])
        value = VERSION if name == "version" else good_reply()
        return _Resp(xmlrpc.client.dumps((value,), methodresponse=True).encode())

    def close(self):
        pass


def test_end_to_end_with_the_real_transport_sends_exactly_version_then_fields_get(tmp_path):
    wire, hosts = [], []

    @oth.mark_as_test_double
    def factory(host):
        hosts.append(host)
        return _Conn(wire)
    rec, out, err = Recorder(), io.StringIO(), io.StringIO()
    answers = iter(good_answers())
    code = vph._run(["--execute", "--json-out", str(tmp_path / "r.json")], input_fn=lambda p: next(answers),
                    getpass_fn=lambda p: KEY, out=out, err=err, require_tty=False,
                    transport_factory=lambda d, s, u: oth.OdooTestHttpTransport(d, s, u, connection_factory=factory),
                    version_fn=lambda: oth.fetch_version(connection_factory=factory))
    assert code == 0, err.getvalue()
    assert set(hosts) == {"192.168.1.4:8080"}
    assert [w["url"] for w in wire] == ["/xmlrpc/2/common", "/xmlrpc/2/object"]
    first, name1 = xmlrpc.client.loads(wire[0]["body"])
    second, name2 = xmlrpc.client.loads(wire[1]["body"])
    assert (name1, first) == ("version", ())
    assert KEY.encode() not in wire[0]["body"] and DB.encode() not in wire[0]["body"]       # the keyless request
    assert name2 == "execute_kw" and second[:5] == (DB, int(UID), KEY, "purchase.order", "fields_get")
    assert "authenticate" not in {xmlrpc.client.loads(w["body"])[1] for w in wire}


# ---------------- static ----------------
def test_script_uses_only_the_new_transport_and_never_the_old_connector_or_https_transport():
    for banned in ("verify_odoo_metadata", "xmlrpc_connector", "app.sync.rpc_transport", "OdooXmlRpcTransport",
                   "xmlrpc.client", "ServerProxy", "http.client", "socket", "import ssl", "urllib", "import requests", "httpx",
                   "app.config", "ODOO_PROD", "ENV_PRODUCTION", "https://", "search_read", "authenticate(", ".authenticate"):
        assert banned not in CODE.replace("app.sync.provider", ""), banned


def test_script_reads_no_environment_files_or_argument_secrets():
    for banned in ("os.environ", "environ.get", "environ[", "getenv", "dotenv", ".env", "pgpass", "sys.argv", " open(", "= open(",
                   "--password", "--key", "--login", "--url", "--uid", "--db"):
        assert banned not in CODE, banned


def test_the_secret_is_never_printed_or_formatted():
    tree = ast.parse(SOURCE_FULL)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "print":
            names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            assert not names & {"secret", "db", "uid", "transport", "raw"}, ast.dump(node)[:100]
        if isinstance(node, ast.JoinedStr):
            names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            assert not names & {"secret", "db", "uid"}, ast.dump(node)[:100]
    assert "logging" not in CODE and "traceback" not in CODE


def test_only_the_new_script_module_is_importable_from_scripts_and_nothing_imports_it():
    names = ("verify_purchase_metadata_http", "odoo_test_http")
    for base in ("app", "desktop"):
        for p in (ROOT / base).rglob("*.py"):
            assert not any(n in p.read_text() for n in names), p
    for other in ("verify_purchase_metadata.py", "verify_odoo_metadata.py", "bootstrap_first_admin.py", "run_dev_server.py"):
        assert "odoo_test_http" not in (ROOT / "scripts" / other).read_text()
