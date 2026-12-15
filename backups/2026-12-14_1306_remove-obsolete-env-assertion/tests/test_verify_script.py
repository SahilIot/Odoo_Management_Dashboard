import importlib.util
import io
import json
import re
import sys
import xmlrpc.client
from pathlib import Path

import pytest

from app.odoo.xmlrpc_connector import APPROVED_MODELS, FIXED_ODOO_URL, XmlRpcConnector
from tests.test_xmlrpc_connector import Fakes, SECRET

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "verify_odoo_metadata.py"
spec = importlib.util.spec_from_file_location("verify_odoo_metadata", SCRIPT)
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)

# New order of prompts: login, database, user id, then the YES confirmation. The key comes last.
DEFAULT_ANSWERS = ("", "mydb", "224", "YES")


class Session:
    """Drives main() with fake prompts and a fake connector backed by Fakes."""

    def __init__(self, answers=DEFAULT_ANSWERS, fakes=None):
        self.fakes, self.answers, self.prompts, self.connector_args = fakes or Fakes(), list(answers), [], None
        self.out, self.err = io.StringIO(), io.StringIO()
        self.secret_prompts = []
        self.events = []
        self.urls_when_key_requested = None
        self.out_when_key_requested = None
        self.env_answer = None          # what is typed at the environment-name prompt (default: the right one)
        self.environment = None
        self.timeout = None

    def input_fn(self, prompt):
        self.prompts.append(prompt)
        self.events.append(("input", prompt))
        if "environment name" in prompt:        # asked after YES, before the key
            return self.env_answer if self.env_answer is not None else self.expected_env
        return self.answers.pop(0)

    def getpass_fn(self, prompt):
        self.secret_prompts.append(prompt)
        self.events.append(("secret", prompt))
        self.urls_when_key_requested = list(self.fakes.urls)
        self.out_when_key_requested = self.out.getvalue()
        return SECRET

    def factory(self, url, db, login, secret, uid=None, environment=None, timeout=None):
        self.connector_args = (url, db, login, uid)
        self.environment = environment
        self.timeout = timeout            # what the script passed on (L5); the real connector validates it too
        self.events.append(("connector", url))
        return XmlRpcConnector(url, db, login, secret, uid=uid, proxy_factory=self.fakes.factory,
                               environment=environment, timeout=30.0 if timeout is None else timeout)

    def run(self, argv=(), environ=None):
        environ = {"ODOO_ENV": "test"} if environ is None else environ
        self.expected_env = environ.get("ODOO_ENV", "test")
        return script.main(list(argv), input_fn=self.input_fn, getpass_fn=self.getpass_fn,
                           connector_factory=self.factory, out=self.out, err=self.err, require_tty=False,
                           environ=environ)

    @property
    def everything(self):
        return self.out.getvalue() + self.err.getvalue() + "".join(self.prompts)


# ---- dry run -------------------------------------------------------------------------------------
def test_dry_run_sends_nothing_and_asks_nothing_and_shows_the_plan():
    s = Session(answers=[])
    assert s.run(["--dry-run"]) == 0
    assert s.fakes.urls == [] and s.prompts == [] and s.secret_prompts == []
    text = s.out.getvalue()
    assert FIXED_ODOO_URL in text and "Dry run" in text and "WARNING: plain HTTP" in text
    assert "No login request is made" in text and "Total: 26 requests" in text
    assert "BLANK" not in text and "WILL be called" not in text and "authenticate" not in text.lower()
    for m in APPROVED_MODELS:
        assert m in text


# ---- ordering: plan and confirmation before the key; nothing sent before confirmation -------------
def test_declining_confirmation_sends_nothing_and_never_asks_for_the_key():
    s = Session(answers=["", "mydb", "224", "no"])
    assert s.run() == 1
    assert s.fakes.urls == [] and s.secret_prompts == [] and s.connector_args is None
    assert "Cancelled. Nothing was sent." in s.out.getvalue()


@pytest.mark.parametrize("answer", ["yes", "Y", "", "YES ok", "y"])
def test_only_exact_YES_confirms(answer):
    s = Session(answers=["", "mydb", "224", answer])
    assert s.run() == 1 and s.secret_prompts == [] and s.fakes.urls == []


def test_details_are_collected_before_the_confirmation_and_the_key_comes_last():
    s = Session()
    assert s.run() == 0
    kinds = [e[0] for e in s.events]
    assert kinds == ["input", "input", "input", "input", "input", "secret", "connector"]
    prompts = [e[1] for e in s.events if e[0] == "input"]
    assert "login" in prompts[0].lower() and "database" in prompts[1].lower()
    assert "user id" in prompts[2].lower() and "YES" in prompts[3] and "environment name" in prompts[4]


def test_no_network_request_and_no_key_before_the_confirmation_has_been_answered():
    s = Session()
    assert s.run() == 0
    assert s.urls_when_key_requested == []            # nothing sent when the key was requested
    assert "=== Plan (nothing has been sent yet) ===" in s.out_when_key_requested


def test_happy_path_defaults_login_uses_hidden_key_and_fixed_url():
    s = Session(answers=["", "mydb", "224", "YES"])
    assert s.run() == 0
    assert s.connector_args == (FIXED_ODOO_URL, "mydb", "claude@nem.co.in", 224)
    assert s.secret_prompts == ["Odoo API key (typing is hidden): "]
    calls = s.fakes.object.calls
    assert len(calls) == 25 and {c[4] for c in calls} == {"check_access_rights", "fields_get"}
    assert s.fakes.common.calls == [("version",)]       # uid supplied: no authenticate


# ---- the plan is accurate for the answers given ----------------------------------------------------
def test_plan_says_no_login_request_is_made_and_counts_26():
    s = Session(answers=["", "mydb", "224", "YES"])
    assert s.run() == 0
    plan = s.out_when_key_requested
    assert "No login request is made" in plan
    assert "Total: 26 requests" in plan
    assert "Odoo user id supplied: 224" in plan
    assert "The login is NOT sent and is NOT used to check the user id" in plan
    assert "WILL be called" not in plan


def test_the_plan_never_suggests_that_authentication_can_be_performed():
    s = Session()
    assert s.run() == 0
    everything = s.everything.lower()
    for phrase in ("authenticate", "will be called", "look it up", "leave blank", "27 requests", "login request will"):
        assert phrase not in everything, phrase
    assert [c[0] for c in s.fakes.common.calls] == ["version"]


def test_plan_and_real_requests_agree():
    for answers, expected in ((["", "mydb", "224", "YES"], 26),):
        s = Session(answers=answers)
        assert s.run() == 0
        sent = len(s.fakes.common.calls) + len(s.fakes.object.calls)
        assert sent == expected and f"Total: {expected} requests" in s.out.getvalue()


# ---- side-effect wording ----------------------------------------------------------------------------
def test_side_effects_are_stated_accurately():
    s = Session()
    assert s.run() == 0
    plan = s.out_when_key_requested
    assert "No business-record create, update or delete operation is performed" in plan
    assert "may log the requests themselves" in plan
    assert "No local file will be written" in plan
    assert "Nothing is written" not in s.everything and "nothing is written" not in s.everything.lower()


def test_json_out_is_announced_as_a_local_file_write(tmp_path):
    target = tmp_path / "meta.json"
    s = Session()
    assert s.run(["--json-out", str(target)]) == 0
    assert "--json-out WRITES a new local file on this computer" in s.out_when_key_requested
    assert str(target) in s.out_when_key_requested
    assert "No local file will be written" not in s.out_when_key_requested


def test_dry_run_with_json_out_says_the_file_is_not_created(tmp_path):
    target = tmp_path / "meta.json"
    s = Session(answers=[])
    assert s.run(["--dry-run", "--json-out", str(target)]) == 0
    text = s.out.getvalue()
    assert text.count("does NOT create that file") == 1
    assert "would be created only during an actual execution" in text
    assert "WRITES a new local file" not in text
    assert not target.exists()
    assert s.prompts == [] and s.fakes.urls == []


def test_identity_wording_does_not_claim_the_login_verifies_the_uid():
    s = Session()
    assert s.run() == 0
    plan = s.out_when_key_requested
    assert "does not confirm that the user id belongs to that login" in plan
    assert "sends no extra request to check" in plan
    assert "together with the API key" in plan


# ---- credentials ----------------------------------------------------------------------------------
def test_a_supplied_uid_means_no_authenticate_call():
    s = Session(answers=["other@x", "mydb", "224", "YES"])
    assert s.run() == 0
    assert [c[0] for c in s.fakes.common.calls] == ["version"]


def test_secret_never_appears_in_any_output_or_prompt():
    s = Session()
    assert s.run() == 0
    assert SECRET not in s.everything


def test_failure_paths_do_not_leak_secret():
    for exc in (xmlrpc.client.Fault(1, "AccessDenied " + SECRET), ConnectionRefusedError(SECRET), RuntimeError(SECRET)):
        s = Session()
        s.fakes.common.raise_exc = exc
        assert s.run() == 1
        assert SECRET not in s.everything


def test_server_fault_text_never_reaches_the_screen():
    s = Session()
    s.fakes.object.raise_exc = xmlrpc.client.Fault(2, "Traceback SERVER-TEXT-9 in odoo/addons/secret_module")
    s.run()
    assert "SERVER-TEXT" not in s.everything and "secret_module" not in s.everything


def test_authentication_failure_reports_and_stops():
    # No login request exists any more: a rejected key/uid shows up on the first object call.
    s = Session()
    s.fakes.object.raise_exc = xmlrpc.client.Fault(1, "odoo.exceptions.AccessDenied: SERVER-TEXT")
    assert s.run() == 1
    assert "OdooAuthenticationError" in s.err.getvalue() and "SERVER-TEXT" not in s.everything
    assert [c[0] for c in s.fakes.common.calls] == ["version"]


def test_unexpected_exception_prints_only_the_type():
    s = Session()
    s.fakes.common.raise_exc = RuntimeError("detail with " + SECRET)
    assert s.run() == 1
    assert "unexpected RuntimeError" in s.err.getvalue() and "detail" not in s.err.getvalue()


# ---- per-model behaviour ----------------------------------------------------------------------------
def test_missing_model_is_reported_and_remaining_models_continue():
    s = Session()
    s.fakes.object.missing.add("quality.alert")
    assert s.run() == 0
    out = s.out.getvalue()
    assert re.search(r"quality\.alert\s+NOT AVAILABLE", out)
    done = {c[3] for c in s.fakes.object.calls}
    assert {"purchase.order", "project.task", "maintenance.request", "helpdesk.ticket"} <= done


def test_enabled_write_rights_are_reported_prominently():
    s = Session()
    s.fakes.object.rights[("project.task", "write")] = True
    s.fakes.object.rights[("helpdesk.ticket", "create")] = True
    assert s.run() == 0
    out = s.out.getvalue()
    assert "WARNING: this account HAS permission to change data" in out
    assert "project.task: write" in out and "helpdesk.ticket: create" in out
    assert "will not try to change" in out


def test_no_warning_block_when_nothing_enabled_and_no_read_only_claim():
    s = Session()
    assert s.run() == 0
    out = s.out.getvalue()
    assert "HAS permission" not in out
    assert "do not prove the account is read-only" in out
    assert "is read-only" not in out.replace("do not prove the account is read-only", "")


# ---- output file ----------------------------------------------------------------------------------
def test_json_out_has_metadata_but_no_credentials_and_refuses_overwrite(tmp_path):
    target = tmp_path / "meta.json"
    s = Session()
    assert s.run(["--json-out", str(target)]) == 0
    data = json.loads(target.read_text())
    assert set(data["models"]) == set(APPROVED_MODELS)
    blob = target.read_text()
    assert SECRET not in blob and "mydb" not in blob and "claude@nem.co.in" not in blob
    again = Session()
    assert again.run(["--json-out", str(target)]) == 1 and again.fakes.urls == [] and again.prompts == []


# ---- input validation before anything is sent -----------------------------------------------------
def test_bad_uid_input_is_rejected_before_confirmation_and_any_request():
    # Invalid ids are now retried (3 attempts); three bad answers in a row stop the script. Details: tests/test_exit_codes_and_uid.py
    s = Session(answers=["", "mydb", "12abc", "12abc", "12abc"])
    assert s.run() == 1 and s.fakes.urls == [] and s.secret_prompts == []
    assert not any("YES" in p for p in s.prompts)


def test_missing_database_name_is_rejected_before_confirmation_and_any_request():
    s = Session(answers=["", "", "224"])
    assert s.run() == 1 and s.fakes.urls == [] and s.secret_prompts == []
    assert not any("YES" in p for p in s.prompts)


def test_non_interactive_terminal_is_refused(monkeypatch):
    s = Session(answers=[])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    rc = script.main([], input_fn=s.input_fn, getpass_fn=s.getpass_fn, connector_factory=s.factory,
                     out=s.out, err=s.err, require_tty=True, environ={"ODOO_ENV": "test"})
    assert rc == 1 and s.prompts == [] and s.fakes.urls == []


# ---- source checks --------------------------------------------------------------------------------
def test_script_has_no_credential_channels_or_write_calls():
    text = SCRIPT.read_text()
    code = re.sub(r'"""[\s\S]*?"""', "", text)
    for banned in ("os.environ", "getenv", "dotenv", "load_dotenv", "sys.argv", "--password", "--key", "--api-key",
                   "odoo_mcp_server", ".execute_kw(", "xmlrpc.client"):
        assert banned not in code, banned
    assert not re.search(r"\.(search_read|search_count|read_group|create|write|unlink|message_post)\(", code)
    assert "getpass" in code
    assert not (ROOT / ".env").exists()


def test_script_source_has_no_unqualified_nothing_is_written_claim():
    text = SCRIPT.read_text()
    assert "Nothing is written" not in text and "nothing is written" not in text.lower()
