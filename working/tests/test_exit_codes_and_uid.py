"""Exit-code policy, user-id validation and report wording. Offline: fake XML-RPC objects, sockets blocked."""
import json
import xmlrpc.client

import pytest

from app.odoo.xmlrpc_connector import APPROVED_MODELS
from tests.test_verify_script import SCRIPT, Session, script
from tests.test_xmlrpc_connector import SECRET

PROD_ENV = {"ODOO_ENV": "production", "ODOO_PROD_URL": "https://odoo.example.com"}
UNRECOGNISED = xmlrpc.client.Fault(2, "something this tool does not recognise")      # -> protocol error
NOT_ALLOWED = xmlrpc.client.Fault(2, "odoo.exceptions.AccessError: not allowed to access")  # -> access denied


def fail_model(session, model, fault=UNRECOGNISED):
    session.fakes.object.fault_for[model] = fault


def fail_fields_only(session, model):
    obj = session.fakes.object
    original = obj.execute_kw

    def wrapped(db, uid, secret, m, method, args, kwargs):
        if m == model and method == "fields_get":
            raise UNRECOGNISED
        return original(db, uid, secret, m, method, args, kwargs)
    obj.execute_kw = wrapped


# ---- exit-code policy ----------------------------------------------------------------------------------
def test_full_success_exits_0_and_says_so():
    s = Session()
    assert s.run() == 0
    out = s.out.getvalue()
    assert "Summary: 5 of 5 models fully checked; 0 not available in this database (missing); 0 with failed checks" in out
    assert "Exit status 0:" in out


def test_permission_findings_never_change_the_exit_code():
    s = Session()
    for m in APPROVED_MODELS:
        for op in ("create", "write", "unlink"):
            s.fakes.object.rights[(m, op)] = True
    assert s.run() == 0
    assert "WARNING: this account HAS permission to change data" in s.out.getvalue()
    assert "Permission findings above do not affect the exit status" in s.out.getvalue()


def test_read_being_refused_is_a_finding_not_a_failure():
    s = Session()
    s.fakes.object.rights[("purchase.order", "read")] = False
    assert s.run() == 0
    assert "0 with failed checks" in s.out.getvalue()


def test_one_missing_model_is_reported_separately_and_still_exits_0():
    s = Session()
    s.fakes.object.missing.add("quality.alert")
    assert s.run() == 0
    out = s.out.getvalue()
    assert "4 of 5 models fully checked; 1 not available in this database (missing); 0 with failed checks" in out
    assert "NOT AVAILABLE in this database" in out


def test_all_models_missing_is_nothing_verified_exit_4():
    s = Session()
    s.fakes.object.missing.update(APPROVED_MODELS)
    assert s.run() == 4
    assert "0 of 5 models fully checked; 5 not available" in s.out.getvalue()
    assert "NOTHING VERIFIED" in s.out.getvalue()


@pytest.mark.parametrize("fault", [UNRECOGNISED, NOT_ALLOWED])
def test_every_model_failing_exits_4(fault):
    s = Session()
    for m in APPROVED_MODELS:
        fail_model(s, m, fault)
    assert s.run() == 4
    out = s.out.getvalue()
    assert "0 of 5 models fully checked; 0 not available in this database (missing); 5 with failed checks" in out
    assert "Exit status 4:" in out
    assert "failed" in out.lower() and "SERVER" not in out


def test_one_failed_model_among_good_ones_is_partial_exit_3():
    s = Session()
    fail_model(s, "helpdesk.ticket")
    assert s.run() == 3
    out = s.out.getvalue()
    assert "4 of 5 models fully checked; 0 not available in this database (missing); 1 with failed checks" in out
    assert "Exit status 3:" in out and "PARTIAL" in out


def test_field_definitions_failing_alone_is_a_failed_model_not_a_pass():
    s = Session()
    fail_fields_only(s, "project.task")
    assert s.run() == 3


def test_failed_and_missing_models_together_with_some_ok_is_partial_exit_3():
    s = Session()
    s.fakes.object.missing.add("quality.alert")
    fail_model(s, "helpdesk.ticket")
    assert s.run() == 3
    assert "3 of 5 models fully checked; 1 not available in this database (missing); 1 with failed checks" in s.out.getvalue()


def test_only_failed_and_missing_models_with_none_ok_is_exit_4():
    s = Session()
    s.fakes.object.missing.update({"purchase.order", "project.task", "maintenance.request"})
    fail_model(s, "quality.alert")
    fail_model(s, "helpdesk.ticket")
    assert s.run() == 4


@pytest.mark.parametrize("ok,missing,failed,expected", [
    (5, 0, 0, 0), (4, 1, 0, 0), (1, 4, 0, 0), (4, 0, 1, 3), (1, 0, 4, 3), (2, 1, 2, 3),
    (0, 5, 0, 4), (0, 0, 5, 4), (0, 2, 3, 4), (0, 0, 0, 4),
])
def test_exit_code_policy_table(ok, missing, failed, expected):
    summary = {"models_total": ok + missing + failed, "models_ok": ok, "models_missing": missing,
               "models_failed": failed}
    assert script.exit_code_for({"summary": summary}) == expected


@pytest.mark.parametrize("setup,code", [
    (lambda s: None, 0),
    (lambda s: fail_model(s, "project.task"), 3),
    (lambda s: [fail_model(s, m) for m in APPROVED_MODELS], 4),
])
def test_printed_exit_status_matches_the_returned_code(setup, code):
    s = Session()
    setup(s)
    assert s.run() == code
    assert f"Exit status {code}:" in s.out.getvalue()


def test_policy_is_documented_in_the_script():
    doc = script.__doc__
    assert "EXIT CODES" in doc
    for code in ("0  every model", "1  stopped", "2  command-line", "3  PARTIAL", "4  NOTHING VERIFIED"):
        assert code in doc
    assert script.EXIT_OK == 0 and script.EXIT_FATAL == 1 and script.EXIT_PARTIAL == 3
    assert script.EXIT_NOTHING_VERIFIED == 4


def test_fatal_errors_exit_nonzero():
    cases = []
    s = Session(); s.fakes.object.raise_exc = xmlrpc.client.Fault(1, "AccessDenied"); cases.append(s)       # auth
    s = Session(); s.fakes.common.raise_exc = ConnectionRefusedError(); cases.append(s)                      # connection
    s = Session(); s.fakes.common.raise_exc = RuntimeError("x"); cases.append(s)                              # unexpected
    for s in cases:
        assert s.run() == 1
    assert all(s.fakes.object.calls == [] for s in cases[1:])      # connection/unexpected: stopped at version()
    assert Session(answers=[]).run(environ={}) == 1                                                           # configuration
    assert Session(answers=[]).run(environ={"ODOO_ENV": "production"}) == 1
    s = Session(answers=["", "mydb", "224", "no"]); assert s.run() == 1                                       # cancelled
    s = Session(); s.env_answer = "production"; assert s.run() == 1                                           # env mismatch


def test_json_report_is_still_written_for_partial_and_failed_runs(tmp_path):
    for sub, setup, code in (("a", lambda s: fail_model(s, "helpdesk.ticket"), 3),
                             ("b", lambda s: [fail_model(s, m) for m in APPROVED_MODELS], 4)):
        target = tmp_path / f"{sub}.json"
        s = Session()
        setup(s)
        assert s.run(["--json-out", str(target)]) == code
        data = json.loads(target.read_text())
        assert data["summary"]["models_total"] == 5
        assert {e["status"] for e in data["models"].values()} <= {"ok", "missing", "failed"}


def test_json_report_separates_missing_from_failed(tmp_path):
    target = tmp_path / "r.json"
    s = Session()
    s.fakes.object.missing.add("quality.alert")
    fail_model(s, "helpdesk.ticket")
    s.run(["--json-out", str(target)])
    data = json.loads(target.read_text())
    assert data["models"]["quality.alert"]["status"] == "missing" and data["models"]["quality.alert"]["available"] is False
    assert data["models"]["helpdesk.ticket"]["status"] == "failed" and data["models"]["helpdesk.ticket"]["available"] is True
    assert data["summary"] == {"models_total": 5, "models_ok": 3, "models_missing": 1, "models_failed": 1}


def test_json_folder_must_exist_before_anything_is_asked(tmp_path):
    s = Session(answers=[])
    assert s.run(["--json-out", str(tmp_path / "nope" / "r.json")]) == 1
    assert s.prompts == [] and s.fakes.urls == [] and "folder" in s.err.getvalue()


def test_failure_to_save_the_json_is_a_nonzero_exit_without_a_traceback(tmp_path):
    target = tmp_path / "r.json"
    s = Session()
    original = s.getpass_fn

    def getpass_then_create_file(prompt):          # the file appears after the early check, before the write
        target.write_text("someone else's file")
        return original(prompt)
    s.getpass_fn = getpass_then_create_file
    assert s.run(["--json-out", str(target)]) == 1
    assert "NOT saved" in s.err.getvalue() and target.read_text() == "someone else's file"


# ---- user id validation -------------------------------------------------------------------------------
INVALID_UIDS = [
    "", "0", "00", "-1", "-0", "+5", "3.5", "224.0", "1e3", "abc", "12abc", "abc12", "0x10", "0224", "1 2", "2 24",
    "  ", "   ", "\t", " \t ",
    "٣", "٢٢٤", "²", "２２４", "२", "22٤",     # non-ASCII digits
    "2147483648", "99999999999", "9" * 5000, "\x00", "224\x00", "#", "２",
]


@pytest.mark.parametrize("bad", INVALID_UIDS)
def test_invalid_uid_is_rejected_with_a_message_and_the_user_can_retry(bad):
    s = Session(answers=["", "mydb", bad, "224", "YES"])
    assert s.run() == 0                                            # retry succeeded
    err = s.err.getvalue()
    assert "user id" in err and "Please try again (2 attempt(s) left)" in err
    assert sum("user id (required" in p for p in s.prompts) == 2
    assert s.connector_args == ("http://192.168.1.4:8080", "mydb", "claude@nem.co.in", 224)
    assert s.fakes.common.calls == [("version",)]                  # no login request, ever
    assert SECRET not in s.everything


@pytest.mark.parametrize("bad", ["0", "abc", "  ", "-3", "3.5", "٣"])
def test_three_invalid_attempts_stop_cleanly_before_confirmation_or_key(bad):
    s = Session(answers=["", "mydb", bad, bad, bad])
    assert s.run() == 1
    assert "Too many invalid user ids" in s.err.getvalue()
    assert s.fakes.urls == [] and s.secret_prompts == [] and s.connector_args is None
    assert not any("YES" in p for p in s.prompts)


def test_the_first_attempts_are_counted_down_and_a_good_third_attempt_works():
    s = Session(answers=["", "mydb", "x", "0", "224", "YES"])
    assert s.run() == 0
    err = s.err.getvalue()
    assert "(2 attempt(s) left)" in err and "(1 attempt(s) left)" in err


@pytest.mark.parametrize("good,expected", [("1", 1), ("224", 224), (" 224 ", 224), ("\t224", 224), ("2147483647", 2147483647)])
def test_valid_uids_are_accepted_and_authenticate_is_never_called(good, expected):
    s = Session(answers=["", "mydb", good, "YES"])
    assert s.run() == 0
    assert s.connector_args[3] == expected
    assert s.fakes.common.calls == [("version",)]
    assert "No login request is made" in s.out_when_key_requested
    assert s.err.getvalue() == ""


@pytest.mark.parametrize("raw", INVALID_UIDS + ["", "5", " 5 "])
def test_parse_uid_never_raises_and_always_gives_either_an_id_or_a_message(raw):
    uid, problem = script.parse_uid(raw)
    assert (uid is None) != (problem is None)
    assert uid is None or (isinstance(uid, int) and 0 < uid <= 2147483647)


def test_closing_the_input_stops_cleanly_without_a_traceback():
    for where in ("uid", "yes", "env", "key"):
        s = Session()
        original_input, original_getpass = s.input_fn, s.getpass_fn

        def input_fn(prompt, where=where, original=original_input):
            if (where == "uid" and "user id" in prompt) or (where == "yes" and "YES" in prompt) \
                    or (where == "env" and "environment name" in prompt):
                raise EOFError
            return original(prompt)

        def getpass_fn(prompt, where=where, original=original_getpass):
            if where == "key":
                raise KeyboardInterrupt
            return original(prompt)
        s.input_fn, s.getpass_fn = input_fn, getpass_fn
        assert s.run() == 1, where
        assert "Stopped" in s.err.getvalue() and s.fakes.urls == [], where
        assert "Traceback" not in s.everything


# ---- report wording -------------------------------------------------------------------------------------
def test_test_report_wording_makes_no_claim_about_database_contents(tmp_path):
    target = tmp_path / "r.json"
    s = Session()
    assert s.run(["--json-out", str(target)]) == 0
    label = json.loads(target.read_text())["report_label"]
    assert label == "TEST ENVIRONMENT REPORT - configured test server; database contents not independently verified."
    assert label in s.out.getvalue()


def test_production_report_wording_is_equally_neutral(tmp_path):
    target = tmp_path / "r.json"
    s = Session()
    assert s.run(["--json-out", str(target)], environ=PROD_ENV) == 0
    label = json.loads(target.read_text())["report_label"]
    assert label == "PRODUCTION ENVIRONMENT REPORT - configured production server; database contents not independently verified."


def test_no_wording_implies_the_database_has_no_production_data():
    text = SCRIPT.read_text().lower()
    for phrase in ("not production data", "no production data", "without production data", "contains no production",
                   "development/testing server"):
        assert phrase not in text, phrase


def test_json_still_excludes_database_name_login_and_key(tmp_path):
    target = tmp_path / "r.json"
    s = Session()
    assert s.run(["--json-out", str(target)]) == 0
    blob = target.read_text()
    assert "mydb" not in blob and "claude@nem.co.in" not in blob and SECRET not in blob


# ---- the UID is mandatory and the script can never log in ---------------------------------------------
class _TripwireConnector:
    """Stand-in that fails the test if anything logs in or asks for a login."""
    def __init__(self, uid):
        self.uid, self.environment, self.base_url, self.is_encrypted = uid, "test", "http://192.168.1.4:8080", False
        self.calls = []

    def server_version(self):
        self.calls.append("version")
        return {"server_version": "17.0+e"}

    def authenticate(self):
        raise AssertionError("authenticate() must never be called by the verification script")

    def ensure_uid(self):
        raise AssertionError("ensure_uid() must never be called by the verification script")

    def check_access(self, model, op):
        self.calls.append(("access", model, op))
        return op == "read"

    def fields_metadata(self, model):
        self.calls.append(("fields", model))
        return {"name": {"string": "Name", "type": "char", "readonly": False, "required": True}}


def test_pressing_enter_on_the_uid_prompt_is_refused_and_asked_again():
    s = Session(answers=["", "mydb", "", "224", "YES"])
    assert s.run() == 0
    assert "A user id is required" in s.err.getvalue() and "Please try again (2 attempt(s) left)" in s.err.getvalue()
    assert s.connector_args[3] == 224
    assert [c[0] for c in s.fakes.common.calls] == ["version"]


@pytest.mark.parametrize("answers", [
    ["", "mydb", "", "", ""],                               # Enter, Enter, Enter
    ["", "mydb", "", "  ", "abc"],                          # empty, spaces, letters
    ["", "mydb", "0", "-1", "3.5"],
    ["", "mydb", "٣", "224x", ""],
])
def test_repeated_failures_never_authenticate_never_ask_for_the_key_and_send_nothing(answers):
    s = Session(answers=answers)
    assert s.run() == 1
    assert "Too many invalid user ids" in s.err.getvalue()
    assert s.secret_prompts == [] and s.connector_args is None
    assert s.fakes.urls == [] and s.fakes.common.calls == [] and s.fakes.object.calls == []
    assert not any("YES" in p or "environment name" in p or "API key" in p for p in s.prompts)


def test_empty_uid_never_reaches_the_connector_even_after_other_valid_answers():
    s = Session(answers=["other@x", "mydb", "", "", ""])
    assert s.run() == 1 and s.connector_args is None and s.fakes.common.calls == []


def test_collect_refuses_a_connector_without_a_uid_and_does_not_log_in():
    c = _TripwireConnector(uid=None)
    with pytest.raises(script.OdooConfigurationError):
        script.collect(c)
    assert c.calls == []        # L6: the missing user id is caught BEFORE the first request, version() included


def test_collect_with_a_uid_never_touches_authenticate_or_ensure_uid():
    c = _TripwireConnector(uid=224)
    result = script.collect(c)
    assert result["summary"]["models_ok"] == 5 and c.calls[0] == "version"


def test_full_script_run_never_calls_authenticate_even_on_a_real_connector_with_fakes():
    s = Session()
    assert s.run() == 0
    assert all(call[0] != "authenticate" for call in s.fakes.common.calls)


def test_the_script_source_has_no_login_path_and_no_login_wording():
    import re
    text = SCRIPT.read_text()
    code = re.sub(r'"""[\s\S]*?"""', "", text)
    assert "authenticate" not in text.lower()
    for banned in (".ensure_uid", "ensure_uid(", ".authenticate", "uid_known", "BLANK", "blank", "look it up"):
        assert banned not in text, banned
    assert "ensure_uid" not in code


def test_help_and_docstring_never_say_authentication_is_possible(capsys):
    doc = script.__doc__.lower()
    assert "required" in doc and "never logs in" in doc
    for phrase in ("authenticate", "login lookup", "leave the user id blank", "look it up"):
        assert phrase not in doc, phrase
    s = Session(answers=[])
    with pytest.raises(SystemExit) as exit_info:
        script.main(["--help"], out=s.out, err=s.err, environ={"ODOO_ENV": "test"})
    assert exit_info.value.code == 0
    shown = capsys.readouterr().out.lower()
    assert "--dry-run" in shown and "--json-out" in shown
    for phrase in ("authenticate", "blank", "login request", "look it up"):
        assert phrase not in shown, phrase


def test_the_connector_keeps_its_own_login_method_but_the_script_has_no_way_to_reach_it():
    from app.odoo.xmlrpc_connector import XmlRpcConnector
    assert hasattr(XmlRpcConnector, "authenticate") and hasattr(XmlRpcConnector, "ensure_uid")   # unrelated, kept
    code = SCRIPT.read_text()
    assert "XmlRpcConnector.authenticate" not in code and ".authenticate(" not in code
