#!/usr/bin/env python3
"""Odoo metadata verification (Phase 2B). Review this file before you run it.

ORDER OF EVENTS (nothing is sent to Odoo until step 3 is confirmed):
  1. You are asked for the Odoo login (for your records only; it is never sent), the database name
     and the Odoo user id. The user id is REQUIRED: digits 0-9 only, from 1 to 2147483647. An empty
     or invalid answer is explained and you may retry, 3 attempts in total.
  2. The exact request plan is shown, plus the side effects. You are then asked to type YES.
  3. Only after YES AND after you type the environment name exactly as ODOO_ENV has it (test or
     production): with --json-out, the report's temporary file is created first (so a folder that cannot
     be written stops the run now), then the API key is requested with hidden input, and the requests
     are sent. Any mismatch stops the script before the key is requested.

WHAT IT SENDS to the Odoo address of the environment chosen by ODOO_ENV (test or production; see app/config.py):
  1. common.version()                                  (no credentials)
  2. For each of 5 models, 4 times: check_access_rights(<read|create|write|unlink>, raise_exception=False)
  3. For each of 5 models: fields_get(attributes=[string, type, readonly, required, relation])
This script never logs in: it makes no authentication request. The user id you supply is used directly.
No business-record create, update or delete operation is performed, and no records are read,
searched or counted.

SIDE EFFECTS (not hidden):
  * With --json-out, a new local report file with field metadata (no credentials, no login, no user id)
    is created on this computer. The path is checked before anything is asked or sent: the folder must
    exist and be writable and no file may be there. The report is first written under a temporary name
    in the same folder and moved into place only when complete, so a half-written report is not left
    behind. It is created with owner-only permissions where the operating system supports file modes.
    An existing file is never overwritten. If the run does not finish, the temporary file is removed.
  * Python itself may create __pycache__ folders with compiled .pyc files next to the project's modules
    (app/__pycache__ and app/odoo/__pycache__) when the project folder is writable. They contain
    compiled code only: no credentials and no report data. Start the script with `python3 -B` (or set
    PYTHONDONTWRITEBYTECODE=1) so that Python does not create them. A read-only project folder also
    prevents them, because Python skips the cache silently when it cannot write.
  * Odoo or its web server may log the requests themselves; that is outside this script's control.

USER ID ORDER: a missing or invalid user id stops the script before ANY request, including the
common.version() request. The id is checked when it is typed and checked again before the first request.

TIMEOUT: ODOO_TIMEOUT (seconds, 1 to 300, default 30) is validated when the script starts and is passed
to the connector. Each network operation (connecting, sending, waiting for a reply) waits at most that
long. It is not a limit for the whole run.

EXIT CODES (also printed at the end of every completed run):
  0  every model that exists was fully checked (4 access checks + field definitions). Models that
     Odoo reports as not installed are listed separately and do not make a run fail.
  1  stopped before or during the run: configuration, cancelled, invalid input, authentication,
     connection or any other fatal error. No usable result.
  2  command-line usage error (reserved by argparse).
  3  PARTIAL: at least one model was fully checked and at least one model had failed checks.
  4  NOTHING VERIFIED: no model could be fully checked (all failed, all missing, or a mix).
  Permission findings (create/write/unlink = YES) are findings about the account. They print a
  warning but never change the exit code.

IDENTITY: the user id and the API key you type together decide which Odoo account the object calls
run as. The login is never sent and is not checked against the user id, and the script sends no extra
request to check, so make sure the user id is the right one.

ENVIRONMENT: ODOO_ENV must be set to "test" or "production" (nothing is guessed). Test uses the
approved test address over plain HTTP (warning shown). Production needs ODOO_PROD_URL, which must be
https://, and certificates are always verified. Environment variables are used only to choose the
environment and the address; the script refuses to run if the OTHER environment's credentials are set.

CREDENTIALS: typed at the prompts only. The API key uses hidden input. Credentials are never read
from a .env file or command-line arguments. The configuration loader may read the selected
environment's ODOO_*_DB/USERNAME/PASSWORD variables into memory (and refuses to run if the OTHER
environment's are set), but this script never uses them, never prints them and never saves them.
The only file this script itself creates is the optional --json-out report (and its temporary file, which
is removed). Python may additionally create __pycache__ folders (see SIDE EFFECTS). Use dedicated TEST
credentials with test, production ones with production.

Usage (from the project folder, in a terminal; -B stops Python from creating __pycache__ folders):
    ODOO_ENV=test python3 -B scripts/verify_odoo_metadata.py --dry-run   # shows the plan, no prompts, sends nothing
    ODOO_ENV=test python3 -B scripts/verify_odoo_metadata.py      # asks questions, shows the plan, asks YES
    ODOO_ENV=test python3 -B scripts/verify_odoo_metadata.py --json-out /full/path/result.json   # also saves metadata
Needs only the Python standard library.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import secrets
import stat
import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import ENV_TEST, ConfigError, load_settings  # noqa: E402
from app.odoo.xmlrpc_connector import (  # noqa: E402
    ACCESS_OPERATIONS,
    APPROVED_MODELS,
    FIELD_ATTRIBUTES,
    TEST_ODOO_URL,
    OdooAccessDenied,
    OdooAuthenticationError,
    OdooConfigurationError,
    OdooConnectionError,
    OdooError,
    OdooModelUnavailable,
    OdooProtocolError,
    XmlRpcConnector,
)

DEFAULT_LOGIN = "claude@nem.co.in"

EXIT_OK = 0
EXIT_FATAL = 1            # (2 is reserved for argparse usage errors)
EXIT_PARTIAL = 3
EXIT_NOTHING_VERIFIED = 4
EXIT_MEANINGS = {
    EXIT_OK: "every existing model was fully checked",
    EXIT_FATAL: "stopped; no usable result",
    EXIT_PARTIAL: "PARTIAL: some models were checked, others had failed checks",
    EXIT_NOTHING_VERIFIED: "NOTHING VERIFIED: no model could be fully checked",
}

MAX_UID = 2_147_483_647   # XML-RPC integers are 32-bit signed
MAX_UID_ATTEMPTS = 3

LIMITS_NOTE = (
    "NOTE: these checks show model-level access rights only. They do not prove the account is "
    "read-only everywhere: other models, record rules and server-side methods are not covered, and "
    "the client allowlist in this script does not restrict what Odoo itself would permit."
)

HTTP_NOTE = "WARNING: plain HTTP. Your login and API key will NOT be encrypted in transit."

REPORT_FILE_MODE = 0o600   # owner read/write only, where the operating system supports file modes
_REPORT_FLAGS = (os.O_WRONLY | os.O_CREAT | os.O_EXCL            # exclusive: never opens an existing name
                 | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
_JSON_OPTIONS = {"indent": 2, "sort_keys": True}   # ONE set of options for the pre-check and the real write
_REPORT_REPLACED = ("The temporary report file was replaced while the checks were running. "
                    "Nothing was saved.")
_REPORT_APPEARED = "A file with that name appeared while the checks were running. It was not overwritten."


class ReportError(Exception):
    """The report file could not be prepared or saved. Messages are fixed text (no secret, no server text)."""


def check_report_destination(path_text: str) -> str | None:
    """Return a message if a NEW report file cannot be created at this path, else None. Creates nothing.

    The path is used as typed (a relative path is relative to the current folder). A file, directory or
    symbolic link (even a broken one) that is already there counts as 'exists', so nothing is overwritten.
    """
    if not path_text.strip() or "\x00" in path_text:
        return "The --json-out path is not valid: give a file name."
    path = Path(path_text)
    if os.path.lexists(path):
        return f"Refusing to overwrite existing file: {path_text}"
    try:
        folder = path.resolve().parent
    except (OSError, RuntimeError, ValueError):
        return "The --json-out path is not valid."
    if not folder.is_dir():
        return f"The folder for --json-out does not exist: {folder}"
    if not os.access(folder, os.W_OK | os.X_OK):
        return f"The folder for --json-out is not writable: {folder}"
    return None


class PendingReport:
    """A report file that is prepared BEFORE any request is sent and published only when it is complete.

    prepare()  creates an empty temporary file next to the final path (exclusive creation, owner-only mode).
               This is the real writability test; it happens before the key is requested.
    save()     first converts the results to JSON with exactly the options of the real write (a failure here
               touches no file), writes them to the temporary file, checks that the temporary file is still
               the one this run created (same device and inode, not a link), then publishes it under the final
               name WITHOUT overwriting anything: a hard link that does not follow symbolic links, into the
               folder that was resolved when the file was prepared (so a symbolic link that is retargeted later
               cannot redirect the report). The link fails if the name exists. Where such hard links are
               unavailable it falls back to an exclusive create of the final name and removes that file
               again if writing fails.
    discard()  removes the temporary file; safe to call at any time and any number of times.
    """

    def __init__(self, path_text: str):
        self.path = Path(path_text)
        self._fd: int | None = None
        self._tmp: Path | None = None
        self._dest: Path | None = None             # final name inside the folder resolved by prepare()
        self._ident: tuple[int, int] | None = None  # (device, inode) of the temporary file this run created

    def prepare(self) -> None:
        try:
            folder, name = self.path.resolve().parent, self.path.name
        except (OSError, RuntimeError, ValueError):
            raise ReportError("The --json-out path is not valid.") from None
        for _ in range(5):
            tmp = folder / f".{name}.{secrets.token_hex(6)}.tmp"
            try:
                self._fd = os.open(tmp, _REPORT_FLAGS, REPORT_FILE_MODE)
            except FileExistsError:
                continue
            except (OSError, ValueError) as exc:
                raise ReportError(f"The report file could not be prepared ({type(exc).__name__}).") from None
            self._tmp = tmp                        # set first, so discard() removes it even if fstat fails
            try:
                info = os.fstat(self._fd)
            except OSError as exc:
                self.discard()
                raise ReportError(f"The report file could not be prepared ({type(exc).__name__}).") from None
            self._dest, self._ident = folder / name, (info.st_dev, info.st_ino)
            return
        raise ReportError("The report file could not be prepared (no free temporary name).")

    @staticmethod
    def _dump(fd: int, result: dict) -> None:
        try:
            fh = os.fdopen(fd, "w", encoding="utf-8")
        except BaseException:
            os.close(fd)
            raise
        with fh:                                   # closes the descriptor in every case
            json.dump(result, fh, **_JSON_OPTIONS)
            fh.flush()
            os.fsync(fh.fileno())

    def save(self, result: dict) -> None:
        try:
            json.dumps(result, **_JSON_OPTIONS)    # same options as the real write: fails here, before any file is changed
        except (TypeError, ValueError, OverflowError, RecursionError):
            raise ReportError("The results could not be converted to JSON, so no file was written.") from None
        if self._fd is None or self._tmp is None or self._dest is None or self._ident is None:
            raise ReportError("The report file was not prepared.")
        fd, self._fd = self._fd, None              # _dump closes it; discard() must not close it a second time
        try:
            self._dump(fd, result)
            if not self._temp_is_ours():
                raise ReportError(_REPORT_REPLACED)
            try:
                # atomic and exclusive (fails if the name exists); never follows a symbolic link; the folder
                # is the one resolved in prepare(), not the path as typed
                os.link(self._tmp, self._dest, follow_symlinks=False)
            except FileExistsError:
                raise ReportError(_REPORT_APPEARED) from None
            except (OSError, NotImplementedError):
                self._publish_without_links(result)
        except ReportError:
            raise
        except OSError as exc:
            raise ReportError(f"The report could not be saved ({type(exc).__name__}).") from None
        finally:
            self.discard()

    def _temp_is_ours(self) -> bool:
        try:
            info = os.lstat(self._tmp)             # lstat: a symbolic link is reported as a link, not followed
        except OSError:
            return False
        return stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) == self._ident

    def _publish_without_links(self, result: dict) -> None:
        try:
            fd = os.open(self._dest, _REPORT_FLAGS, REPORT_FILE_MODE)    # exclusive: fails if the name exists
        except FileExistsError:
            raise ReportError(_REPORT_APPEARED) from None
        try:
            self._dump(fd, result)
        except BaseException:
            try:
                os.remove(self._dest)              # this run created it a moment ago: do not leave a half-written file
            except OSError:
                pass
            raise

    def discard(self) -> None:
        fd, tmp, self._fd, self._tmp, self._dest, self._ident = self._fd, self._tmp, None, None, None, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp is not None:
            try:
                os.remove(tmp)
            except OSError:
                pass


def parse_uid(raw: str):
    """Return (uid, None) for a valid id, or (None, message) for ANY other input (an id is required).
    Never raises.

    Valid: ASCII digits, first digit 1-9, up to 2147483647, no sign, no decimal point, no leading zero,
    no spaces inside. Empty and whitespace-only input are invalid: the id is required.
    """
    text = raw.strip()
    if text == "":
        return None, "A user id is required. Type the numeric Odoo user id of the account that owns the API key."
    if len(text) > 10 or not all(c in "0123456789" for c in text):
        return None, "The user id must be a whole number made of the digits 0-9 only (no signs, spaces, decimals or letters)."
    if text[0] == "0":
        return None, "The user id must be a positive whole number without a leading zero."
    value = int(text)
    if value > MAX_UID:
        return None, f"The user id must not be larger than {MAX_UID}."
    return value, None


def object_call_count() -> int:
    return len(APPROVED_MODELS) * (len(ACCESS_OPERATIONS) + 1)


def environment_lines(environment: str) -> list[str]:
    if environment == ENV_TEST:
        return ["Environment : TEST (development and testing only). Use dedicated TEST credentials only; "
                "never a production key."]
    return ["Environment : PRODUCTION (https, certificate verification on). Use a production key here only, "
            "never a test key."]


def plan_lines(url: str = TEST_ODOO_URL, timeout: float | None = None) -> list[str]:
    timeout_line = [] if timeout is None else [
        f"Time limit : each network operation waits at most {timeout:g} seconds (ODOO_TIMEOUT)."]
    return [
        f"Odoo address : {url}",
        "Requests that will be sent:",
        "  1. POST /xmlrpc/2/common  version()   (no credentials)",
        "  2. POST /xmlrpc/2/object  execute_kw ... check_access_rights(op, raise_exception=False)",
        f"       for each of {len(ACCESS_OPERATIONS)} operations ({', '.join(ACCESS_OPERATIONS)}) "
        f"on each of {len(APPROVED_MODELS)} models",
        f"  3. POST /xmlrpc/2/object  execute_kw ... fields_get(attributes={list(FIELD_ATTRIBUTES)})",
        f"       once for each of the {len(APPROVED_MODELS)} models",
        "Models: " + ", ".join(APPROVED_MODELS),
        *timeout_line,
        "No login request is made: the script uses the user id you supply.",
        f"Total: {1 + object_call_count()} requests. No records are read, searched or counted.",
    ]


def identity_lines(db: str, uid: int) -> list[str]:
    return [
        f"Database: {db}",
        f"Odoo user id supplied: {uid}",
        f"Identity for the {object_call_count()} object calls: the user id above together with the API key you "
        "will type.",
        "The login is NOT sent and is NOT used to check the user id. This script does not confirm that the user "
        "id belongs to that login, and sends no extra request to check. Make sure the user id is the right one.",
    ]


def side_effect_lines(json_out: str | None, dry_run: bool = False) -> list[str]:
    lines = ["Side effects:",
             "  - No business-record create, update or delete operation is performed, and no records are read, "
             "searched or counted.",
             "  - No login request is made by this script."]
    lines.append("  - Odoo or its web server may log the requests themselves. That is outside this script's control.")
    if json_out and dry_run:
        lines.append(f"  - --json-out was given ({json_out}), but this dry run does NOT create that file. "
                     "The file would be created only during an actual execution (field metadata and access "
                     "flags, no credentials; an existing file is never overwritten).")
        lines.append("    The path was checked: the folder exists and is writable and no file is there yet. "
                     "Nothing was created by that check.")
    elif json_out:
        lines.append(f"  - --json-out WRITES a new local file on this computer: {json_out} "
                     "(field metadata and access flags, no credentials). An existing file is never overwritten.")
        lines.append("    It is built under a temporary name in the same folder and moved into place only when "
                     "complete, with owner-only permissions where the operating system supports them.")
    else:
        lines.append("  - No local file will be written by this script (--json-out was not used).")
    lines.append("  - Python itself may create __pycache__ folders (compiled code only, no credentials) next to "
                 "the project files. Start with python3 -B to prevent that.")
    return lines


def collect(connector: XmlRpcConnector, models=APPROVED_MODELS) -> dict:
    """Run the approved checks. Connection and login failures abort; per-model problems are recorded.

    Each model ends in exactly one status: "ok" (4 access checks and field definitions obtained),
    "missing" (Odoo says the model does not exist here) or "failed" (a check did not complete).
    The answers themselves (for example create = YES) are findings, not failures.
    """
    env = connector.environment
    if connector.uid is None:    # BEFORE the first request: this script never logs in, so a user id is mandatory
        raise OdooConfigurationError("A user id is required; this script does not log in.")
    result: dict = {
        "report_label": (f"{env.upper()} ENVIRONMENT REPORT - configured {env} server; "
                         "database contents not independently verified."),
        "environment": env,
        "server_url": connector.base_url,
        "transport_encrypted": connector.is_encrypted,
        "odoo_version": connector.server_version(),
        "models": {},
    }
    for model in models:
        entry: dict = {"status": "ok", "available": True, "access": {}, "field_count": None, "fields": None,
                       "notes": []}
        result["models"][model] = entry

        def missing():
            entry["available"] = False
            entry["status"] = "missing"
            entry["notes"].append("Model does not exist in this database.")

        try:
            for op in ACCESS_OPERATIONS:
                entry["access"][op] = connector.check_access(model, op)
        except OdooModelUnavailable:
            missing()
            continue
        except OdooAccessDenied:
            entry["status"] = "failed"
            entry["notes"].append("Access check refused for this account.")
        except OdooProtocolError as err:
            entry["status"] = "failed"
            entry["notes"].append(f"Access check failed: {err}")
        try:
            fields = connector.fields_metadata(model)
            entry["fields"], entry["field_count"] = fields, len(fields)
        except OdooModelUnavailable:
            missing()
        except OdooAccessDenied:
            entry["status"] = "failed"
            entry["notes"].append("Field definitions refused for this account.")
        except OdooProtocolError as err:
            entry["status"] = "failed"
            entry["notes"].append(f"Field definitions failed: {err}")
    statuses = [e["status"] for e in result["models"].values()]
    result["summary"] = {
        "models_total": len(statuses),
        "models_ok": statuses.count("ok"),
        "models_missing": statuses.count("missing"),
        "models_failed": statuses.count("failed"),
    }
    return result


def exit_code_for(result: dict) -> int:
    """The exit-code policy for a completed run. Permission findings never change it."""
    summary = result["summary"]
    if summary["models_ok"] == 0:
        return EXIT_NOTHING_VERIFIED
    if summary["models_failed"] > 0:
        return EXIT_PARTIAL
    return EXIT_OK


def render(result: dict, out) -> None:
    p = lambda s="": print(s, file=out)  # noqa: E731
    p()
    p("=== Results ===")
    p(result["report_label"])
    p(f"Environment: {result['environment']}   Server: {result['server_url']}")
    v = result["odoo_version"]
    p(f"Odoo version reported: {v.get('server_version', 'unknown')}")
    p("Transport: " + ("HTTPS" if result["transport_encrypted"] else "plain HTTP (credentials not encrypted)"))
    p()
    p(f"{'model':<22}{'read':<9}{'create':<9}{'write':<9}{'unlink':<9}fields")
    enabled = []
    for model, e in result["models"].items():
        if not e["available"]:
            p(f"{model:<22}NOT AVAILABLE in this database")
            continue
        cells = []
        for op in ACCESS_OPERATIONS:
            val = e["access"].get(op)
            cells.append("?" if val is None else ("YES" if val else "no"))
            if val and op != "read":
                enabled.append(f"{model}: {op}")
        count = "?" if e["field_count"] is None else str(e["field_count"])
        p(f"{model:<22}" + "".join(f"{c:<9}" for c in cells) + count)
        for note in e["notes"]:
            p(f"    note: {note}")
    p()
    sm = result["summary"]
    p(f"Summary: {sm['models_ok']} of {sm['models_total']} models fully checked; "
      f"{sm['models_missing']} not available in this database (missing); "
      f"{sm['models_failed']} with failed checks (shown as '?').")
    p()
    if enabled:
        p("!!! WARNING: this account HAS permission to change data on these models:")
        for item in enabled:
            p(f"      - {item}")
        p("    This script did not change anything and will not try to change these permissions.")
        p("    An Odoo administrator must decide whether to restrict the account.")
    else:
        p("No create/write/unlink right was reported on the models that were checked.")
    p(LIMITS_NOTE)
    code = exit_code_for(result)
    p()
    p(f"Exit status {code}: {EXIT_MEANINGS[code]}. (Permission findings above do not affect the exit status.)")


def _ask(prompt: str, input_fn) -> str:
    return input_fn(prompt).strip()


def main(argv=None, **kwargs) -> int:
    """Run the script. Closing the input (Ctrl-D) or pressing Ctrl-C stops it cleanly with exit code 1."""
    err = kwargs.get("err") or sys.stderr
    try:
        return _run(argv, **kwargs)
    except (EOFError, KeyboardInterrupt):
        print("\nInput ended or the run was interrupted. Stopped.", file=err)
        return EXIT_FATAL


def _run(argv=None, *, input_fn=input, getpass_fn=getpass.getpass, connector_factory=XmlRpcConnector,
         out=None, err=None, require_tty=True, environ=None) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    parser = argparse.ArgumentParser(description="Odoo metadata verification (read-only checks).")
    parser.add_argument("--dry-run", action="store_true",
                        help="show the plan and exit; no prompts, nothing is sent")
    parser.add_argument("--json-out", metavar="PATH", help="also write field metadata to a new JSON file (no secrets)")
    args = parser.parse_args(argv)

    # The environment is explicit (ODOO_ENV) and is checked before anything else, including prompts.
    try:
        settings = load_settings(environ)  # None -> process environment (read inside app/config.py)
    except ConfigError as exc:
        print(f"Configuration problem: {exc}", file=err)
        return 1
    if settings.odoo_env is None:
        print("ODOO_ENV is not set. Set it to 'test' or 'production' (nothing is guessed).", file=err)
        return 1
    environment, target_url = settings.odoo_env, settings.odoo_url
    is_http = target_url.startswith("http://")

    # The report path is checked before anything is asked or sent, also for a dry run. This check creates nothing.
    if args.json_out is not None:
        problem = check_report_destination(args.json_out)
        if problem:
            print(problem, file=err)
            return 1

    if args.dry_run:
        for line in environment_lines(environment):
            print(line, file=out)
        print("", file=out)
        for line in plan_lines(url=target_url, timeout=settings.odoo_timeout) \
                + side_effect_lines(args.json_out, dry_run=True):
            print(line, file=out)
        if is_http:
            print("\n" + HTTP_NOTE, file=out)
        print("\nDry run: no prompts were shown and nothing was sent.", file=out)
        return 0
    if require_tty and not sys.stdin.isatty():
        print("Run this in an interactive terminal so the API key can be typed with hidden input.", file=err)
        return 1

    # Step 1: details only. Nothing is sent and no key is requested yet.
    print("First a few details. Nothing is sent to Odoo and no API key is requested until you confirm the plan.",
          file=out)
    login = _ask(f"Odoo login, for your records only; it is never sent [{DEFAULT_LOGIN}]: ", input_fn) or DEFAULT_LOGIN
    db = _ask("Odoo database name (required): ", input_fn)
    if not db:
        print("The database name is required.", file=err)
        return 1
    uid = None
    for attempt in range(1, MAX_UID_ATTEMPTS + 1):
        uid, problem = parse_uid(input_fn("Odoo user id (required, a number): "))
        if problem is None:
            break
        print(problem, file=err)
        if attempt < MAX_UID_ATTEMPTS:
            print(f"Please try again ({MAX_UID_ATTEMPTS - attempt} attempt(s) left).", file=err)
    else:
        print("Too many invalid user ids. Stopped: no API key was requested and nothing was sent.", file=err)
        return EXIT_FATAL

    # Step 2: the accurate plan for these answers, then confirmation.
    print("\n=== Plan (nothing has been sent yet) ===", file=out)
    for line in environment_lines(environment) + [""] + identity_lines(db, uid) + [""] \
            + plan_lines(url=target_url, timeout=settings.odoo_timeout):
        print(line, file=out)
    print("", file=out)
    for line in side_effect_lines(args.json_out):
        print(line, file=out)
    if is_http:
        print("\n" + HTTP_NOTE, file=out)
    if _ask("\nType YES to continue, anything else cancels: ", input_fn) != "YES":
        print("Cancelled. Nothing was sent.", file=out)
        return 1

    # Step 3a: the operator must type the selected environment name. It must match ODOO_ENV exactly.
    # A mismatch stops here: the key is never requested, and nothing is sent.
    typed_env = _ask("Type the environment name this key is for (test or production): ", input_fn)
    if typed_env != environment:
        print("The environment name did not match ODOO_ENV. Stopped: no API key was requested and nothing was sent.",
              file=out)
        return 1

    # Step 3b: the report file (only with --json-out) is prepared BEFORE the key is requested and before any
    # request: an unwritable folder stops the run here. The temporary file is always removed at the end.
    report = PendingReport(args.json_out) if args.json_out else None
    try:
        if report is not None:
            try:
                report.prepare()
            except ReportError as exc:
                print(f"{exc} Stopped: no API key was requested and nothing was sent.", file=err)
                return 1

        # Step 3c: only now the key is requested (hidden input) and requests are sent.
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                secret = getpass_fn("Odoo API key (typing is hidden): ")
            except getpass.GetPassWarning:
                print("Hidden input is not available here; stopping so the key is never echoed.", file=err)
                return 1

        try:
            connector = connector_factory(target_url, db, login, secret, uid=uid, environment=environment,
                                          timeout=settings.odoo_timeout)
            result = collect(connector)
        except (OdooConfigurationError, OdooConnectionError, OdooAuthenticationError, OdooError) as exc:
            print(f"\nStopped: {type(exc).__name__}: {exc}", file=err)
            return EXIT_FATAL
        except Exception as exc:  # never print an unexpected message: it could contain request details
            print(f"\nStopped: unexpected {type(exc).__name__}.", file=err)
            return 1
        finally:
            secret = None  # noqa: F841

        render(result, out)
        if report is not None:
            try:
                report.save(result)
            except ReportError as exc:
                print(f"\nThe results above were NOT saved to {args.json_out}. {exc}", file=err)
                return EXIT_FATAL
            print(f"\nField metadata saved to {args.json_out} (contains no credentials).", file=out)
        return exit_code_for(result)
    finally:
        if report is not None:
            report.discard()


if __name__ == "__main__":
    sys.exit(main())
