"""Tests for the L3-L6 changes to the verification script. Offline: fake XML-RPC objects, sockets blocked.

L3  documentation of __pycache__ and `python3 -B`
L4  report file: path checked early, real writability test before any request, exclusive creation,
    temporary file + move into place, owner-only permissions, safe handling of JSON and disk errors
L5  ODOO_TIMEOUT is validated, passed to the connector and reaches the socket layer
L6  a missing or invalid user id stops the script before the very first request (common.version() included)
Also: authenticate()/ensure_uid() are never called, and only the approved 26-request plan is sent.
"""
import errno
import getpass
import json
import os
import socket
import stat

import pytest

from app.odoo.xmlrpc_connector import (ACCESS_OPERATIONS, APPROVED_MODELS, FIELD_ATTRIBUTES, OdooConfigurationError,
                                       XmlRpcConnector)
from tests.test_exit_codes_and_uid import PROD_ENV, _TripwireConnector
from tests.test_verify_script import SCRIPT, Session, script
from tests.test_xmlrpc_connector import COMMON, OBJECT, SECRET, Fakes


def listing(folder):
    return sorted(os.listdir(folder))


def symlink_or_skip(target, link):
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are not available here")


# =====================================================================================================
# L3 - documentation
# =====================================================================================================
def test_docstring_explains_that_python_may_create_pycache_and_that_dash_B_prevents_it():
    doc = script.__doc__
    assert "__pycache__" in doc and ".pyc" in doc
    assert "python3 -B" in doc and "PYTHONDONTWRITEBYTECODE=1" in doc
    assert "read-only project folder" in doc


def test_docstring_no_longer_claims_the_report_is_the_only_file_that_can_appear():
    text = SCRIPT.read_text()
    assert "The only file this script can create" not in text
    assert "The only file this script itself creates is the optional --json-out report" in text


def test_usage_examples_use_dash_B():
    usage = [line for line in script.__doc__.splitlines() if "ODOO_ENV=test python3" in line]
    assert len(usage) == 3 and all("python3 -B scripts/verify_odoo_metadata.py" in line for line in usage)


@pytest.mark.parametrize("json_out", [None, "r.json"])
@pytest.mark.parametrize("dry_run", [False, True])
def test_runtime_side_effects_mention_pycache_and_dash_B(json_out, dry_run):
    text = "\n".join(script.side_effect_lines(json_out, dry_run=dry_run))
    assert "__pycache__" in text and "python3 -B" in text and "no credentials" in text


def test_the_no_report_file_sentence_is_still_there_and_no_unqualified_claim_was_added():
    text = "\n".join(script.side_effect_lines(None))
    assert "No local file will be written by this script" in text
    assert "nothing is written" not in text.lower()


# =====================================================================================================
# L4 - report path checks (before anything is asked or sent)
# =====================================================================================================
def test_check_report_destination_accepts_a_new_file_in_a_writable_folder(tmp_path):
    assert script.check_report_destination(str(tmp_path / "new.json")) is None
    assert listing(tmp_path) == []                       # the check creates nothing


def test_check_report_destination_refuses_every_kind_of_existing_target(tmp_path):
    (tmp_path / "file.json").write_text("x")
    (tmp_path / "adir").mkdir()
    symlink_or_skip(tmp_path / "file.json", tmp_path / "link.json")
    symlink_or_skip(tmp_path / "missing-target", tmp_path / "broken.json")
    for name in ("file.json", "adir", "link.json", "broken.json"):
        assert "Refusing to overwrite existing file" in script.check_report_destination(str(tmp_path / name)), name


@pytest.mark.parametrize("bad", ["", "   ", "a\x00b.json"])
def test_check_report_destination_refuses_empty_and_nul_paths(bad):
    assert "not valid" in script.check_report_destination(bad)


def test_check_report_destination_requires_an_existing_folder(tmp_path):
    assert "does not exist" in script.check_report_destination(str(tmp_path / "nope" / "r.json"))


def test_check_report_destination_requires_a_writable_folder(tmp_path, monkeypatch):
    real = os.access
    monkeypatch.setattr(os, "access", lambda p, m, *a, **k: False if str(p) == str(tmp_path.resolve()) else real(p, m, *a, **k))
    assert "not writable" in script.check_report_destination(str(tmp_path / "r.json"))


@pytest.mark.parametrize("kind", ["file", "dir", "symlink", "broken_symlink"])
def test_existing_target_is_refused_before_any_prompt_or_request(tmp_path, kind):
    target = tmp_path / "r.json"
    victim = tmp_path / "victim.txt"
    victim.write_text("original")
    if kind == "file":
        target.write_text("original")
    elif kind == "dir":
        target.mkdir()
    elif kind == "symlink":
        symlink_or_skip(victim, target)
    else:
        symlink_or_skip(tmp_path / "does-not-exist", target)
    s = Session(answers=[])
    assert s.run(["--json-out", str(target)]) == 1
    assert "Refusing to overwrite existing file" in s.err.getvalue()
    assert s.prompts == [] and s.secret_prompts == [] and s.fakes.urls == []
    assert victim.read_text() == "original"
    assert not any(n.endswith(".tmp") for n in listing(tmp_path))


def test_a_folder_that_cannot_be_written_is_refused_before_any_prompt(tmp_path, monkeypatch):
    real = os.access
    monkeypatch.setattr(os, "access", lambda p, m, *a, **k: False if str(p) == str(tmp_path.resolve()) else real(p, m, *a, **k))
    s = Session(answers=[])
    assert s.run(["--json-out", str(tmp_path / "r.json")]) == 1
    assert "not writable" in s.err.getvalue()
    assert s.prompts == [] and s.fakes.urls == [] and listing(tmp_path) == []


def test_dry_run_checks_the_report_path_but_creates_nothing(tmp_path):
    s = Session(answers=[])
    assert s.run(["--dry-run", "--json-out", str(tmp_path / "r.json")]) == 0
    assert "The path was checked" in s.out.getvalue() and "Nothing was created by that check" in s.out.getvalue()
    assert listing(tmp_path) == [] and s.prompts == [] and s.fakes.urls == []
    (tmp_path / "taken.json").write_text("x")
    bad = Session(answers=[])
    assert bad.run(["--dry-run", "--json-out", str(tmp_path / "taken.json")]) == 1
    assert "Refusing to overwrite" in bad.err.getvalue() and "Dry run" not in bad.out.getvalue()


def test_empty_json_out_value_is_refused(tmp_path):
    s = Session(answers=[])
    assert s.run(["--json-out", ""]) == 1 and "not valid" in s.err.getvalue() and s.prompts == []


# =====================================================================================================
# L4 - real writability test before the key and before any request
# =====================================================================================================
def test_the_report_is_prepared_before_the_key_is_requested_and_before_any_request(tmp_path):
    target = tmp_path / "meta.json"
    s = Session()
    seen = {}
    original = s.getpass_fn

    def spy(prompt):
        seen["files"] = listing(tmp_path)
        seen["urls"] = list(s.fakes.urls)
        tmp_files = [n for n in seen["files"] if n.endswith(".tmp")]
        seen["mode"] = stat.S_IMODE((tmp_path / tmp_files[0]).stat().st_mode) if tmp_files else None
        return original(prompt)
    s.getpass_fn = spy
    assert s.run(["--json-out", str(target)]) == 0
    assert seen["urls"] == []                                    # nothing sent yet
    assert len(seen["files"]) == 1 and seen["files"][0].startswith(".meta.json.") and seen["files"][0].endswith(".tmp")
    if os.name != "nt":
        assert seen["mode"] == 0o600                             # private from the moment it exists


def test_failure_to_create_the_temporary_file_stops_before_the_key_and_any_request(tmp_path, monkeypatch):
    real_open = os.open

    def fake_open(path, flags, mode=0o777, *a, **k):
        if str(path).endswith(".tmp"):
            raise PermissionError(errno.EACCES, "denied")
        return real_open(path, flags, mode, *a, **k)
    monkeypatch.setattr(os, "open", fake_open)
    s = Session()
    assert s.run(["--json-out", str(tmp_path / "r.json")]) == 1
    assert "could not be prepared" in s.err.getvalue() and "no API key was requested" in s.err.getvalue()
    assert s.secret_prompts == [] and s.fakes.urls == [] and s.connector_args is None
    assert listing(tmp_path) == []


def test_success_leaves_only_the_report_no_temporary_files(tmp_path):
    s = Session()
    assert s.run(["--json-out", str(tmp_path / "meta.json")]) == 0
    assert listing(tmp_path) == ["meta.json"]
    assert "saved to" in s.out.getvalue()


@pytest.mark.skipif(os.name == "nt", reason="file modes are not supported on this platform")
def test_report_is_owner_only_even_with_a_permissive_umask(tmp_path):
    old = os.umask(0)
    try:
        assert Session().run(["--json-out", str(tmp_path / "meta.json")]) == 0
    finally:
        os.umask(old)
    assert stat.S_IMODE((tmp_path / "meta.json").stat().st_mode) == 0o600


# =====================================================================================================
# L4 - exclusive creation: nothing can be overwritten
# =====================================================================================================
def test_file_that_appears_during_the_run_is_not_overwritten(tmp_path):
    target = tmp_path / "r.json"
    s = Session()
    original = s.getpass_fn

    def appears(prompt):
        target.write_text("someone else's file")
        return original(prompt)
    s.getpass_fn = appears
    assert s.run(["--json-out", str(target)]) == 1
    assert "NOT saved" in s.err.getvalue() and "was not overwritten" in s.err.getvalue()
    assert "Traceback" not in s.err.getvalue()
    assert target.read_text() == "someone else's file"
    assert listing(tmp_path) == ["r.json"]                       # temporary file removed


def test_symlink_that_appears_during_the_run_is_not_followed(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("original")
    target = tmp_path / "r.json"
    s = Session()
    original = s.getpass_fn

    def appears(prompt):
        symlink_or_skip(victim, target)
        return original(prompt)
    s.getpass_fn = appears
    assert s.run(["--json-out", str(target)]) == 1
    assert "NOT saved" in s.err.getvalue() and victim.read_text() == "original"
    assert listing(tmp_path) == ["r.json", "victim.txt"]


def test_second_run_with_the_same_path_is_refused_and_the_first_report_is_unchanged(tmp_path):
    target = tmp_path / "meta.json"
    assert Session().run(["--json-out", str(target)]) == 0
    first = target.read_text()
    again = Session()
    assert again.run(["--json-out", str(target)]) == 1 and again.fakes.urls == [] and again.prompts == []
    assert target.read_text() == first and listing(tmp_path) == ["meta.json"]


def _no_hard_links(monkeypatch):
    def refuse(*a, **k):
        raise OSError(errno.EPERM, "hard links are not supported here")
    monkeypatch.setattr(os, "link", refuse)


def test_without_hard_links_the_report_is_still_created_exclusively_and_privately(tmp_path, monkeypatch):
    _no_hard_links(monkeypatch)
    old = os.umask(0)
    try:
        s = Session()
        assert s.run(["--json-out", str(tmp_path / "meta.json")]) == 0
    finally:
        os.umask(old)
    data = json.loads((tmp_path / "meta.json").read_text())
    assert set(data["models"]) == set(APPROVED_MODELS)
    assert listing(tmp_path) == ["meta.json"]
    if os.name != "nt":
        assert stat.S_IMODE((tmp_path / "meta.json").stat().st_mode) == 0o600


def test_without_hard_links_an_existing_file_is_still_never_overwritten(tmp_path, monkeypatch):
    _no_hard_links(monkeypatch)
    target = tmp_path / "r.json"
    s = Session()
    original = s.getpass_fn

    def appears(prompt):
        target.write_text("someone else's file")
        return original(prompt)
    s.getpass_fn = appears
    assert s.run(["--json-out", str(target)]) == 1
    assert "NOT saved" in s.err.getvalue() and target.read_text() == "someone else's file"
    assert listing(tmp_path) == ["r.json"]


# =====================================================================================================
# L4 - serialisation and disk errors, no incomplete files
# =====================================================================================================
def test_results_that_cannot_be_converted_to_json_are_handled_without_a_traceback_or_a_file(tmp_path, monkeypatch):
    real_collect = script.collect

    def odd_collect(connector, *a, **k):
        result = real_collect(connector, *a, **k)
        result["unconvertible"] = {1, 2, 3}                      # a set is not JSON
        return result
    monkeypatch.setattr(script, "collect", odd_collect)
    s = Session()
    assert s.run(["--json-out", str(tmp_path / "r.json")]) == 1
    err = s.err.getvalue()
    assert "NOT saved" in err and "could not be converted to JSON" in err and "Traceback" not in err
    assert "=== Results ===" in s.out.getvalue()                 # the results were still shown
    assert listing(tmp_path) == []                               # no report, no temporary file
    assert SECRET not in s.everything


def test_a_write_error_midway_leaves_no_partial_report_and_no_traceback(tmp_path, monkeypatch):
    def failing_dump(obj, fh, **kw):
        fh.write('{"half": ')                                    # half a report is on disk when it fails
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(script.json, "dump", failing_dump)
    s = Session()
    assert s.run(["--json-out", str(tmp_path / "r.json")]) == 1
    err = s.err.getvalue()
    assert "NOT saved" in err and "OSError" in err and "Traceback" not in err and "No space left" not in err
    assert listing(tmp_path) == []


def test_without_hard_links_a_write_error_removes_the_half_written_final_file(tmp_path, monkeypatch):
    _no_hard_links(monkeypatch)
    real_dump, calls = json.dump, {"n": 0}

    def dump(obj, fh, **kw):
        calls["n"] += 1
        if calls["n"] == 1:                                      # the temporary file is written normally
            return real_dump(obj, fh, **kw)
        fh.write('{"half": ')                                    # the exclusive create of the final name fails midway
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(script.json, "dump", dump)
    s = Session()
    assert s.run(["--json-out", str(tmp_path / "r.json")]) == 1
    assert "NOT saved" in s.err.getvalue() and listing(tmp_path) == []


@pytest.mark.parametrize("scenario", ["cancel", "env_mismatch", "ctrl_c", "no_hidden_input", "connection", "access_denied"])
def test_no_temporary_or_partial_file_is_left_when_the_run_does_not_finish(tmp_path, scenario):
    s = Session(answers=["", "mydb", "224", "no"] if scenario == "cancel" else None or ["", "mydb", "224", "YES"])
    if scenario == "env_mismatch":
        s.env_answer = "production"
    elif scenario == "ctrl_c":
        def interrupt(prompt):
            raise KeyboardInterrupt
        s.getpass_fn = interrupt
    elif scenario == "no_hidden_input":
        def echoes(prompt):
            raise getpass.GetPassWarning("Can not control echo on the terminal.")
        s.getpass_fn = echoes
    elif scenario == "connection":
        s.fakes.common.raise_exc = ConnectionRefusedError()
    elif scenario == "access_denied":
        import xmlrpc.client
        s.fakes.object.raise_exc = xmlrpc.client.Fault(1, "odoo.exceptions.AccessDenied")
    assert s.run(["--json-out", str(tmp_path / "r.json")]) == 1
    assert listing(tmp_path) == []


def test_report_contains_metadata_only_no_credentials_login_database_or_user_id(tmp_path):
    target = tmp_path / "meta.json"
    s = Session(answers=["alice.example@corp.test", "dbname_xyz", "987654", "YES"])
    assert s.run(["--json-out", str(target)]) == 0
    blob = target.read_text()
    for secret_like in (SECRET, "alice.example", "corp.test", "dbname_xyz", "987654"):
        assert secret_like not in blob, secret_like
    data = json.loads(blob)
    assert set(data) == {"report_label", "environment", "server_url", "transport_encrypted", "odoo_version", "models",
                         "summary"}
    for entry in data["models"].values():
        assert set(entry) == {"status", "available", "access", "field_count", "fields", "notes"}
    assert "database contents not independently verified" in data["report_label"]


def test_pending_report_unit_behaviour(tmp_path):
    with pytest.raises(script.ReportError):
        script.PendingReport(str(tmp_path / "nope" / "r.json")).prepare()
    r = script.PendingReport(str(tmp_path / "r.json"))
    with pytest.raises(script.ReportError, match="not prepared"):
        r.save({"a": 1})
    r.prepare()
    assert len(listing(tmp_path)) == 1
    r.discard()
    r.discard()                                                   # idempotent
    assert listing(tmp_path) == []
    a, b = script.PendingReport(str(tmp_path / "r.json")), script.PendingReport(str(tmp_path / "r.json"))
    a.prepare()
    b.prepare()                                                   # random names: two reports never collide
    assert len(listing(tmp_path)) == 2
    a.discard()
    b.discard()
    assert listing(tmp_path) == []


def test_script_source_still_has_no_overwrite_or_open_for_write_call():
    code = SCRIPT.read_text()
    assert 'open(args.json_out, "w"' not in code and "os.replace" not in code and "os.rename" not in code
    assert "os.O_EXCL" in code and "os.link(" in code


# =====================================================================================================
# L5 - timeout
# =====================================================================================================
@pytest.mark.parametrize("env_value,expected", [(None, 30.0), ("45", 45.0), ("1", 1.0), ("300", 300.0), ("12.5", 12.5)])
def test_script_passes_the_validated_timeout_to_the_connector(env_value, expected):
    environ = {"ODOO_ENV": "test"}
    if env_value is not None:
        environ["ODOO_TIMEOUT"] = env_value
    s = Session()
    assert s.run(environ=environ) == 0
    assert s.timeout == expected


def test_timeout_is_also_passed_for_production():
    s = Session()
    assert s.run(environ={**PROD_ENV, "ODOO_TIMEOUT": "20"}) == 0
    assert s.timeout == 20.0


@pytest.mark.parametrize("bad", ["0", "0.5", "301", "-5", "abc", "nan", "inf", "1e9"])
def test_invalid_timeout_stops_before_any_prompt_or_request(bad):
    s = Session(answers=[])
    assert s.run(environ={"ODOO_ENV": "test", "ODOO_TIMEOUT": bad}) == 1
    assert "ODOO_TIMEOUT" in s.err.getvalue()
    assert s.prompts == [] and s.fakes.urls == [] and s.connector_args is None


def test_plan_and_dry_run_show_the_time_limit():
    s = Session()
    assert s.run(environ={"ODOO_ENV": "test", "ODOO_TIMEOUT": "45"}) == 0
    assert "each network operation waits at most 45 seconds (ODOO_TIMEOUT)" in s.out_when_key_requested
    d = Session(answers=[])
    assert d.run(["--dry-run"]) == 0 and "waits at most 30 seconds" in d.out.getvalue()
    assert "Total: 26 requests" in d.out.getvalue()


def test_connector_applies_its_timeout_to_both_real_transports_without_network():
    c = XmlRpcConnector("http://192.168.1.4:8080", "d", "l", SECRET, uid=2, timeout=12.5, environment="test")
    http_transport = c._default_factory(c.endpoints[1])._ServerProxy__transport
    assert http_transport.make_connection("192.168.1.4:8080").timeout == 12.5
    p = XmlRpcConnector("https://odoo.example.com", "d", "l", SECRET, uid=2, timeout=7, environment="production")
    https_transport = p._default_factory(p.endpoints[1])._ServerProxy__transport
    assert https_transport.make_connection("odoo.example.com").timeout == 7.0
    assert XmlRpcConnector("http://192.168.1.4:8080", "d", "l", SECRET, uid=2, environment="test")._timeout == 30.0


def test_configured_timeout_reaches_the_socket_layer_through_the_real_connector(monkeypatch, no_network):
    seen = []

    def refuse(address, timeout=None, source_address=None):     # replaces the guard: still opens no socket
        seen.append((address, timeout))
        raise ConnectionRefusedError(errno.ECONNREFUSED, "refused")
    monkeypatch.setattr(socket, "create_connection", refuse)
    s = Session()
    s.expected_env = "test"
    rc = script.main([], input_fn=s.input_fn, getpass_fn=s.getpass_fn, out=s.out, err=s.err, require_tty=False,
                     environ={"ODOO_ENV": "test", "ODOO_TIMEOUT": "17"})
    assert rc == 1 and "connection was refused" in s.err.getvalue()
    assert seen == [(("192.168.1.4", 8080), 17.0)]               # the very first request used 17 seconds
    assert no_network == [] and SECRET not in s.everything


# =====================================================================================================
# L6 - user id is checked before the first request
# =====================================================================================================
def test_collect_refuses_a_missing_uid_before_any_request_tripwire():
    c = _TripwireConnector(uid=None)
    with pytest.raises(OdooConfigurationError):
        script.collect(c)
    assert c.calls == []


def test_collect_refuses_a_missing_uid_before_any_request_real_connector():
    f = Fakes()
    c = XmlRpcConnector("http://192.168.1.4:8080", "d", "l", SECRET, uid=None, proxy_factory=f.factory,
                        environment="test")
    with pytest.raises(OdooConfigurationError, match="user id is required"):
        script.collect(c)
    assert f.urls == [] and f.common.calls == [] and f.object.calls == []     # not even a proxy was created


def test_script_stops_before_any_request_when_the_connector_has_no_uid():
    s = Session()

    def no_uid_factory(url, db, login, secret, uid=None, environment=None, timeout=None):
        return XmlRpcConnector(url, db, login, secret, uid=None, proxy_factory=s.fakes.factory,
                               environment=environment)
    s.factory = no_uid_factory
    assert s.run() == 1
    assert "user id is required" in s.err.getvalue()
    assert s.fakes.urls == [] and s.fakes.common.calls == [] and s.fakes.object.calls == []


@pytest.mark.parametrize("answers", [
    ["", "mydb", "", "", ""], ["", "mydb", "abc", "0", "-3"], ["", "mydb", "2147483648", "٣", "1.5"],
])
def test_invalid_user_ids_never_cause_a_request(answers):
    s = Session(answers=answers)
    assert s.run() == 1
    assert s.fakes.urls == [] and s.fakes.common.calls == [] and s.fakes.object.calls == []
    assert s.secret_prompts == [] and s.connector_args is None


def test_a_valid_id_after_invalid_ones_still_gives_the_normal_run():
    s = Session(answers=["", "mydb", "abc", "", "224", "YES"])
    assert s.run() == 0 and s.connector_args[3] == 224
    assert s.fakes.common.calls == [("version",)] and len(s.fakes.object.calls) == 25


# =====================================================================================================
# authentication is never used; only the approved 26-request plan
# =====================================================================================================
def test_authenticate_and_ensure_uid_are_never_called_on_any_script_path(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(XmlRpcConnector, "authenticate", lambda self: called.append("authenticate"))
    monkeypatch.setattr(XmlRpcConnector, "ensure_uid", lambda self: called.append("ensure_uid"))
    import xmlrpc.client

    def partial(s):
        s.fakes.object.fault_for["helpdesk.ticket"] = xmlrpc.client.Fault(2, "unrecognised")

    def missing(s):
        s.fakes.object.missing.add("quality.alert")

    def denied(s):
        s.fakes.object.raise_exc = xmlrpc.client.Fault(1, "odoo.exceptions.AccessDenied")

    def refused(s):
        s.fakes.common.raise_exc = ConnectionRefusedError()
    for i, setup in enumerate((lambda s: None, partial, missing, denied, refused)):
        s = Session()
        setup(s)
        s.run(["--json-out", str(tmp_path / f"{i}.json")])
        assert all(c[0] != "authenticate" for c in s.fakes.common.calls)
    Session(answers=[]).run(["--dry-run"])
    assert called == []


def test_the_approved_26_request_plan_is_exactly_what_is_sent():
    s = Session()
    assert s.run() == 0
    assert script.object_call_count() == 25 and "Total: 26 requests" in s.out_when_key_requested
    assert s.fakes.common.calls == [("version",)]                 # 1 version request, no credentials
    expected = []
    for model in APPROVED_MODELS:
        for op in ACCESS_OPERATIONS:
            expected.append(("mydb", 224, SECRET, model, "check_access_rights", [op], {"raise_exception": False}))
        expected.append(("mydb", 224, SECRET, model, "fields_get", [], {"attributes": list(FIELD_ATTRIBUTES)}))
    assert s.fakes.object.calls == expected                       # 20 access checks + 5 field definitions
    assert 1 + len(s.fakes.object.calls) == 26
    assert set(s.fakes.urls) == {COMMON, OBJECT}


def test_failures_can_only_reduce_never_increase_the_number_of_requests():
    import xmlrpc.client
    s = Session()
    for m in APPROVED_MODELS:
        s.fakes.object.fault_for[m] = xmlrpc.client.Fault(2, "unrecognised")
    assert s.run() == 4
    assert len(s.fakes.object.calls) <= 25 and s.fakes.common.calls == [("version",)]
    m = Session()
    m.fakes.object.missing.update(APPROVED_MODELS)
    assert m.run() == 4 and len(m.fakes.object.calls) <= 25


def test_script_source_never_references_authentication_or_record_methods():
    import re
    code = re.sub(r'"""[\s\S]*?"""', "", SCRIPT.read_text())
    assert not re.search(r"authenticate|ensure_uid", code)
    assert not re.search(r"\.(search|read|search_read|search_count|create|write|unlink)\(", code)
