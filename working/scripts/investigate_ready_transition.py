
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sys
import tempfile
import xmlrpc.client
from typing import Any, Callable

sys.path.insert(0, os.getcwd())                                   # run it from the project's "working" folder
from scripts.discover_receipt_metadata import (ATTRIBUTES, INSECURE_ACK, OBJECT_PATH, DiscoveryError, MetadataReader,  # noqa: E402
                                               RefusedDestination, check_destination)

FIELDS_GET_MODELS = ("stock.picking", "stock.move", "stock.move.line", "mail.message", "mail.tracking.value")
SEARCH_READ_FIELDS = {
    "stock.picking": ("id", "name", "picking_type_id", "picking_type_code", "state", "create_date", "write_date", "scheduled_date",
                      "date_deadline", "date_done"),
    "mail.message": ("id", "model", "res_id", "date", "message_type", "tracking_value_ids"),
    "mail.tracking.value": ("id", "field_id", "old_value_char", "new_value_char", "create_date"),
    "stock.move.line": ("id", "picking_id", "create_date"),
}
METHODS = ("fields_get", "search_read")
MAX_ROWS = 200
SHOW_SERVER_ERROR = [False]
PROBE_MODELS = ("mail.message", "mail.tracking.value", "stock.move.line")
KEYWORDS = re.compile(r"ready|assign|reserv|transition|waiting|confirm|duration|track|state|status|date", re.I)


class Reader(MetadataReader):
    """Adds exactly the two guarded read calls this investigation needs. Slots are unchanged, so the key stays private."""
    __slots__ = ()

    def _execute(self, model: str, method: str, args: list, kwargs: dict) -> Any:
        if method not in METHODS:
            raise DiscoveryError("Only fields_get and search_read are allowed.")
        if method == "fields_get" and model not in FIELDS_GET_MODELS:
            raise DiscoveryError("This model is not on the fixed list.")
        if method == "search_read":
            allowed = SEARCH_READ_FIELDS.get(model)
            fields = kwargs.get("fields")
            limit = kwargs.get("limit")
            if allowed is None or not isinstance(fields, list) or not fields or not set(fields) <= set(allowed):
                raise DiscoveryError("This model or field list is not allowed.")
            if type(limit) is not int or not 1 <= limit <= MAX_ROWS or set(kwargs) - {"fields", "limit", "order"}:
                raise DiscoveryError("The row limit is not allowed.")
        if self._key is None:
            raise DiscoveryError("Credentials have not been supplied.")
        def send() -> Any:
            try:
                return self._proxy(OBJECT_PATH).execute_kw(self._db, self._uid, self._key, model, method, args, kwargs)
            except xmlrpc.client.Fault as fault:
                # Only the exception CLASS NAME is kept (for example odoo.exceptions.AccessError). The server's message is never copied.
                # A traceback names its exception class LAST, so the whole text is scanned and the last class-like token is used.
                found = re.findall(r"\b((?:[A-Za-z_]+\.){0,4}[A-Za-z_]*(?:Error|Exception|Denied))\b", str(fault.faultString or ""))
                kind = found[-1][:80] if found else "none recognised"
                extra = ""
                if SHOW_SERVER_ERROR[0]:           # opt-in, for the owner to read before pasting anywhere: first 200 plain characters only
                    plain = re.sub(r"[^A-Za-z0-9 _.,:'()\-/]", " ", str(fault.faultString or ""))
                    extra = " server said: " + " ".join(plain.split())[:200]
                raise DiscoveryError(f"Odoo refused this request (error type: {kind}; fault code {fault.faultCode if isinstance(fault.faultCode, int) else '?'}).{extra}") from None
        return self._call(send)

    def describe(self, model: str) -> dict[str, dict[str, Any]]:
        raw = self._execute(model, "fields_get", [], {"attributes": list(ATTRIBUTES)})
        if not isinstance(raw, dict):
            raise DiscoveryError("The field definitions reply had an unexpected shape.")
        return {str(k): v for k, v in raw.items() if isinstance(v, dict)}

    def rows(self, model: str, domain: list, fields: list[str], limit: int, order: str | None = None) -> list[dict]:
        kwargs: dict[str, Any] = {"fields": fields, "limit": limit}
        if order:
            kwargs["order"] = order
        raw = self._execute(model, "search_read", [domain], kwargs)
        if not isinstance(raw, list) or not all(isinstance(r, dict) for r in raw):
            raise DiscoveryError("The records reply had an unexpected shape.")
        return raw


def rid(value: Any) -> int | None:
    if isinstance(value, (list, tuple)) and value and isinstance(value[0], int):
        return value[0]
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def label(value: Any) -> str | None:
    return value[1][:80] if isinstance(value, (list, tuple)) and len(value) == 2 and isinstance(value[1], str) else None


def field_summary(per_model: dict[str, dict[str, dict]]) -> dict[str, Any]:
    pick = per_model.get("stock.picking", {})
    candidates = []
    for name, spec in sorted(pick.items()):
        text = f"{name} {spec.get('string') or ''}"
        if spec.get("type") in ("datetime", "date") or name.startswith("x_") or KEYWORDS.search(text):
            candidates.append({"name": name, "label": spec.get("string"), "type": spec.get("type"), "stored": spec.get("store"),
                               "readonly": spec.get("readonly")})
    state = pick.get("state", {})
    return {"picking_state_selection": state.get("selection"), "picking_candidates": candidates,
            "custom_picking_fields": [c["name"] for c in candidates if c["name"].startswith("x_")],
            "has_duration_tracking": "duration_tracking" in pick,
            "message_fields_present": sorted(set(SEARCH_READ_FIELDS["mail.message"]) & set(per_model.get("mail.message", {}))),
            "tracking_fields_present": sorted(set(SEARCH_READ_FIELDS["mail.tracking.value"]) & set(per_model.get("mail.tracking.value", {})))}


def investigate(reader: Reader, say: Callable[[str], None]) -> dict[str, Any]:
    report: dict[str, Any] = {"limitations": []}
    per_model: dict[str, dict[str, dict]] = {}
    for model in FIELDS_GET_MODELS:
        try:
            per_model[model] = reader.describe(model)
            say(f"fields_get {model}: {len(per_model[model])} fields")
        except DiscoveryError as exc:
            report["limitations"].append(f"fields_get {model}: {exc}")
            say(f"fields_get {model}: NOT AVAILABLE ({exc})")
    report["fields"] = field_summary(per_model)
    say("stock.picking state values: " + json.dumps(report["fields"]["picking_state_selection"]))
    say("custom (x_) fields on stock.picking: " + (", ".join(report["fields"]["custom_picking_fields"]) or "none"))
    say("stock.picking date / status related fields:")
    for c in report["fields"]["picking_candidates"]:
        say(f"   {c['name']:<32} {str(c['type']):<10} stored={c['stored']}  '{c['label']}'")

    # The operation type is found by NAME only (both words, any order, any operation code), because the code is not known in advance.
    report["probes"] = {}
    say("Permission probe (reads record id 0, which returns nothing; shows whether the account may read the model at all):")
    for model in PROBE_MODELS:
        try:
            reader.rows(model, [("id", "=", 0)], ["id"], 1)
            report["probes"][model] = "readable"
        except DiscoveryError as exc:
            report["probes"][model] = str(exc)
        say(f"   {model:<22} {report['probes'][model]}")
    base = [("picking_type_id.name", "ilike", "QC"), ("picking_type_id.name", "ilike", "NEM"), ("state", "=", "assigned")]
    picks_fields = list(SEARCH_READ_FIELDS["stock.picking"])
    samples: dict[int, dict] = {}
    for order in ("id desc", "id asc"):
        for row in reader.rows("stock.picking", base, picks_fields, 3, order):
            if isinstance(row.get("id"), int):
                samples[row["id"]] = row
    report["sample_count"] = len(samples)
    say(f"Ready 'QC NEM' receipts sampled (newest 3 + oldest 3): {len(samples)}")
    if not samples:
        report["limitations"].append("No Ready receipt whose operation type name contains both 'QC' and 'NEM' was found.")
        say("None found. Operation types of the newest Ready transfers (names and counts only), to find the right one:")
        counts: dict[str, int] = {}
        for row in reader.rows("stock.picking", [("state", "=", "assigned")], ["id", "picking_type_id", "picking_type_code"], MAX_ROWS, "id desc"):
            key = f"{label(row.get('picking_type_id'))}  [{row.get('picking_type_code')}]"
            counts[key] = counts.get(key, 0) + 1
        report["ready_operation_types"] = counts
        for key, n in sorted(counts.items(), key=lambda kv: -kv[1]):
            say(f"   {n:>4}  {key}")
        return report
    ids = sorted(samples)

    messages: list[dict] = []
    values: dict[int, dict] = {}
    msg_fields = list(SEARCH_READ_FIELDS["mail.message"])
    attempts = (("messages with tracking values", [("model", "=", "stock.picking"), ("res_id", "in", ids), ("tracking_value_ids", "!=", False)]),
                ("all messages of these receipts (ids, dates and types only; no text)", [("model", "=", "stock.picking"), ("res_id", "in", ids)]))
    for name, domain in attempts:
        try:
            messages = [m for m in reader.rows("mail.message", domain, msg_fields, MAX_ROWS, "id asc") if m.get("tracking_value_ids")]
            report["message_query_used"] = name
            say(f"mail.message query ({name}): OK, {len(messages)} message(s) carry tracked changes")
            break
        except DiscoveryError as exc:
            report["limitations"].append(f"mail.message query '{name}': {exc}")
            say(f"mail.message query ({name}): FAILED - {exc}")
    if "message_query_used" in report:
        try:
            tv_ids = sorted({t for m in messages for t in (m.get("tracking_value_ids") or []) if isinstance(t, int)})[:MAX_ROWS]
            if tv_ids:
                for v in reader.rows("mail.tracking.value", [("id", "in", tv_ids)], list(SEARCH_READ_FIELDS["mail.tracking.value"]), MAX_ROWS):
                    values[v["id"]] = v
            say(f"mail.tracking.value query: OK, {len(values)} value row(s)")
        except DiscoveryError as exc:
            report["limitations"].append(f"mail.tracking.value could not be read: {exc}")
            say(f"mail.tracking.value query: FAILED - {exc}")
    direct: dict[int, list[dict]] = {}
    if "message_query_used" not in report:
        # Third route: no mail.message at all. The tracking values of ONE receipt at a time, selected through their own message link.
        try:
            for pid in ids:
                rows = reader.rows("mail.tracking.value", [("mail_message_id.model", "=", "stock.picking"), ("mail_message_id.res_id", "=", pid)],
                                   list(SEARCH_READ_FIELDS["mail.tracking.value"]), 100, "id asc")
                direct[pid] = rows
            report["message_query_used"] = "tracking values read directly, one receipt at a time"
            say(f"mail.tracking.value direct query: OK, {sum(len(v) for v in direct.values())} value row(s) for {len(ids)} receipts")
        except DiscoveryError as exc:
            report["limitations"].append(f"mail.tracking.value direct query: {exc}")
            say(f"mail.tracking.value direct query: FAILED - {exc}")
    history_ok = "message_query_used" in report and not any("mail.tracking.value could not" in x for x in report["limitations"])
    report["tracking_history_readable"] = history_ok
    lines: dict[int, list[dict]] = {}
    try:
        for ml in reader.rows("stock.move.line", [("picking_id", "in", ids)], list(SEARCH_READ_FIELDS["stock.move.line"]), MAX_ROWS, "id asc"):
            lines.setdefault(rid(ml.get("picking_id")) or 0, []).append(ml)
    except DiscoveryError as exc:
        report["limitations"].append(f"stock.move.line could not be read: {exc}")

    by_pick: dict[int, list[dict]] = {}
    for m in messages:
        pid = m.get("res_id")
        for t in m.get("tracking_value_ids") or []:
            v = values.get(t)
            if v:
                by_pick.setdefault(pid, []).append({"time": m.get("date"), "field": label(v.get("field_id")), "from": v.get("old_value_char"),
                                                    "to": v.get("new_value_char"), "value_row_created": v.get("create_date")})
    for pid, rows in direct.items():                       # times come from the tracking value rows (written together with the change)
        for v in rows:
            by_pick.setdefault(pid, []).append({"time": v.get("create_date"), "field": label(v.get("field_id")), "from": v.get("old_value_char"),
                                                "to": v.get("new_value_char"), "value_row_created": v.get("create_date")})
    report["samples"] = []
    for pid in ids:
        s = samples[pid]
        changes = by_pick.get(pid, [])
        ready = [c for c in changes if str(c["to"]).strip().lower() == "ready"]
        proxy = min((l.get("create_date") for l in lines.get(pid, []) if l.get("create_date")), default=None)
        entry = {"id": pid, "reference": s.get("name"), "operation_type": label(s.get("picking_type_id")), "operation_code": s.get("picking_type_code"), "state": s.get("state"),
                 "create_date": s.get("create_date"), "scheduled_date": s.get("scheduled_date"), "write_date": s.get("write_date"),
                 "tracked_changes": changes, "ready_transition_recorded": bool(ready),
                 "ready_transition_time": ready[-1]["time"] if ready else None,
                 "ready_source": "mail.message.date (via mail.tracking.value on field '%s')" % ready[-1]["field"] if ready else None,
                 "proxy_first_move_line_created": proxy}
        report["samples"].append(entry)
        say("")
        say(f"[{pid}] {entry['reference']}  type={entry['operation_type']} [{entry['operation_code']}]  state={entry['state']}")
        say(f"    created {entry['create_date']}   scheduled {entry['scheduled_date']}   last write {entry['write_date']}")
        say(f"    tracked state/field changes: {len(changes) if history_ok else 'UNKNOWN (tracking history could not be read)'}")
        for c in changes:
            say(f"      {c['time']}  {c['field']}: {c['from']} -> {c['to']}")
        say(f"    Ready transition recorded: {'YES at ' + str(entry['ready_transition_time']) if ready else ('NO' if history_ok else 'UNKNOWN')}"
            f"   | proxy only (first reservation line created): {proxy}")
    n = sum(1 for e in report["samples"] if e["ready_transition_recorded"])
    report["summary"] = {"sampled": len(ids), "with_recorded_ready_transition": n}
    say("")
    say(f"SUMMARY: {n} of {len(ids)} sampled receipts have a recorded Waiting -> Ready change." + ("" if history_ok else
        "  (NOT a finding: the tracking history could not be read, so absence is unknown)"))
    return report


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Read-only investigation of the Ready transition time of Incoming QC NEM receipts.")
    p.add_argument("--environment", required=True, choices=("test", "production"))
    p.add_argument("--url", required=True)
    p.add_argument("--allow-insecure-http", action="store_true")
    p.add_argument("--execute", action="store_true")
    p.add_argument("--json-out")
    p.add_argument("--show-server-error", action="store_true", help="also print the first 200 plain characters of Odoo's refusal text")
    return p


def run(argv: list[str], *, input_fn=input, getpass_fn=getpass.getpass, isatty=None, proxy_factory=None, out=None, err=None) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    isatty = isatty or (lambda: sys.stdin.isatty() and sys.stdout.isatty())

    def say(text: str = "") -> None:
        print(text, file=out)

    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    try:
        base = check_destination(args.environment, args.url, args.allow_insecure_http)
    except RefusedDestination as exc:
        print(f"REFUSED: {exc}", file=err)
        return 2
    insecure = base.startswith("http://")
    say(f"Destination : {base} ({'PLAIN HTTP, NOT ENCRYPTED - test server only' if insecure else 'HTTPS, certificate verified'})")
    say("Methods     : fields_get and search_read only. No write, action or delete method exists in this tool.")
    say("Reads       : field definitions; up to 6 sample receipts (ids, reference, type, state, dates); tracking ids, times and old/new state")
    say("              text; reservation-line ids and creation times. No message text, attachment, partner or user data.")
    if not args.execute:
        say("DRY RUN: nothing was sent. Add --execute to run it.")
        return 0
    if not isatty():
        print("STOPPED: an interactive terminal is required.", file=err)
        return 1
    try:
        if input_fn("Type YES to send these requests: ").strip() != "YES":
            say("Not confirmed. Nothing was sent.")
            return 1
        if insecure and input_fn(f"Plain HTTP. Type exactly '{INSECURE_ACK}' to continue: ").strip() != INSECURE_ACK:
            say("Not confirmed. Nothing was sent.")
            return 1
        reader = Reader(base, proxy_factory)
        database = input_fn("Database name (not shown again, not saved): ").strip()
        uid_text = input_fn("Numeric user id (not shown again, not saved): ").strip()
        if not re.fullmatch(r"[0-9]{1,10}", uid_text):
            raise DiscoveryError("The user id must be a whole number from 1 to 2147483647.")
        reader.set_credentials(database, int(uid_text), "placeholder")
        reader.set_credentials(database, int(uid_text), getpass_fn("API key (hidden; use a dedicated read-only key): "))
        SHOW_SERVER_ERROR[0] = bool(args.show_server_error)
        report = investigate(reader, say)
        if args.json_out:
            path = os.path.abspath(os.path.expanduser(args.json_out))
            if os.path.exists(path):
                raise DiscoveryError("The report file already exists; it is never overwritten.")
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".tmp_")
            with os.fdopen(fd, "w") as fh:
                json.dump(report, fh, indent=2, default=str)
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
            say(f"Report saved (owner-only): {path}")
    except DiscoveryError as exc:
        print(f"STOPPED: {exc}", file=err)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("STOPPED: input was cancelled.", file=err)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
