
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sys
import tempfile
import xmlrpc.client
from datetime import datetime, timezone
from typing import Any, Callable

sys.path.insert(0, os.getcwd())                                   # run it from the project's "working" folder
from scripts.discover_receipt_metadata import (ATTRIBUTES, INSECURE_ACK, OBJECT_PATH, DiscoveryError, MetadataReader,  # noqa: E402
                                               RefusedDestination, check_destination)

FIELDS_GET_MODELS = ("quality.alert", "quality.alert.stage", "stock.picking", "mail.message", "mail.tracking.value")
SEARCH_READ_FIELDS = {
    "quality.alert.stage": ("id", "name", "sequence", "fold", "done"),
    "quality.alert": ("id", "name", "stage_id", "picking_id", "product_id", "product_tmpl_id", "team_id", "priority", "create_date", "write_date",
                      "date_assign", "date_close", "company_id", "duration_tracking"),
    "stock.picking": ("id", "name", "picking_type_id", "picking_type_code", "state", "purchase_id", "origin", "partner_id"),
    "mail.message": ("id", "model", "res_id", "date", "message_type", "tracking_value_ids"),
    "mail.tracking.value": ("id", "field_id", "old_value_char", "new_value_char", "create_date"),
}
METHODS = ("fields_get", "search_read")
MAX_ROWS = 200
SHOW_SERVER_ERROR = [False]
PROBE_MODELS = ("quality.alert", "quality.alert.stage", "mail.message", "mail.tracking.value")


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


def rid(value: Any) -> int | None:
    if isinstance(value, (list, tuple)) and value and isinstance(value[0], int):
        return value[0]
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def label(value: Any) -> str | None:
    return value[1][:80] if isinstance(value, (list, tuple)) and len(value) == 2 and isinstance(value[1], str) else None


def usable(reader_fields: dict[str, dict], model: str) -> list[str]:
    """The allowed fields that really exist on this server (a field that is not there is simply left out)."""
    return [f for f in SEARCH_READ_FIELDS[model] if (f in reader_fields.get(model, {}) or f == "id") and f != "duration_tracking"]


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
    qa = per_model.get("quality.alert", {})
    say("quality.alert date / stage related fields:")
    for name, spec in sorted(qa.items()):
        if spec.get("type") in ("datetime", "date") or name.startswith("x_") or re.search(r"stage|date|track|duration|state", f"{name} {spec.get('string') or ''}", re.I):
            say(f"   {name:<28} {str(spec.get('type')):<10} stored={spec.get('store')}  tracking={spec.get('tracking')}  '{spec.get('string')}'")
    report["stage_field_tracked"] = qa.get("stage_id", {}).get("tracking")
    say(f"stage_id tracked in Odoo history (tracking attribute): {report['stage_field_tracked']}")
    say("quality.alert fields that look like links to a receipt / order: " +
        ", ".join(n for n, s in sorted(qa.items()) if s.get("type") in ("many2one", "many2many") and re.search(r"picking|purchase|order|move", n)) )
    say(f"stock.picking has purchase_id: {'purchase_id' in per_model.get('stock.picking', {})}")

    report["probes"] = {}
    say("Permission probe (reads record id 0, which returns nothing):")
    for model in PROBE_MODELS:
        try:
            reader.rows(model, [("id", "=", 0)], ["id"], 1)
            report["probes"][model] = "readable"
        except DiscoveryError as exc:
            report["probes"][model] = str(exc)
        say(f"   {model:<24} {report['probes'][model]}")

    stages: list[dict] = []
    try:
        stages = reader.rows("quality.alert.stage", [], usable(per_model, "quality.alert.stage"), MAX_ROWS, "sequence asc")
        report["stages"] = [{k: v for k, v in s.items()} for s in stages]
        say(f"Stages ({len(stages)}), in order:")
        for s in stages:
            say(f"   [{s.get('id')}] {str(s.get('name'))[:60]}  sequence={s.get('sequence')} folded={s.get('fold')} closing_stage={s.get('done')}")
    except DiscoveryError as exc:
        report["limitations"].append(f"quality.alert.stage: {exc}")
        say(f"quality.alert.stage: FAILED - {exc}")

    alerts: list[dict] = []
    try:
        alerts = reader.rows("quality.alert", [], usable(per_model, "quality.alert"), MAX_ROWS, "id desc")
    except DiscoveryError as exc:
        report["limitations"].append(f"quality.alert could not be read: {exc}")
        say(f"quality.alert: FAILED - {exc}")
        return report
    say(f"Newest {len(alerts)} alerts read.")
    per_stage: dict[str, int] = {}
    for a in alerts:
        per_stage[label(a.get("stage_id")) or "?"] = per_stage.get(label(a.get("stage_id")) or "?", 0) + 1
    report["alerts_per_stage_in_sample"] = per_stage
    say("Alerts per stage (in this sample): " + json.dumps(per_stage))
    for field in ("date_assign", "date_close", "create_date", "write_date"):
        filled = sum(1 for a in alerts if a.get(field))
        say(f"   {field:<12} filled on {filled} of {len(alerts)} alerts")

    # ---- Odoo's own "Status time" (duration_tracking): computed on the server, so it may work even though the history is not readable ----
    report["duration_tracking"] = {"field_present": "duration_tracking" in qa}
    say("")
    say("Odoo 'Status time' field (duration_tracking), read separately for the 200 alerts:")
    if "duration_tracking" in qa:
        try:
            dur = {r["id"]: r.get("duration_tracking") for r in reader.rows("quality.alert", [("id", "in", [a["id"] for a in alerts])], ["id", "duration_tracking"], MAX_ROWS)}
            report["duration_tracking"]["readable"] = True
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            say(f"   readable. Comparison time used (UTC, this computer): {now:%Y-%m-%d %H:%M:%S}")
            shown, withcur = 0, 0
            checks = []
            for a in alerts:
                d = dur.get(a["id"])
                sid = rid(a.get("stage_id"))
                if isinstance(d, str):
                    try:
                        d = json.loads(d)
                    except ValueError:
                        d = None
                if not isinstance(d, dict):
                    continue
                if sid is not None and str(sid) in {str(k) for k in d}:
                    withcur += 1
                if label(a.get("stage_id")) == "Solved" or shown >= 14:
                    continue
                shown += 1
                cur = next((v for k, v in d.items() if str(k) == str(sid)), None)
                created = datetime.strptime(a["create_date"], "%Y-%m-%d %H:%M:%S") if a.get("create_date") else None
                age = (now - created).total_seconds() if created else None
                entry = {"id": a["id"], "stage": label(a.get("stage_id")), "raw": d, "current_stage_value": cur, "seconds_since_created": age,
                         "number_of_stages_in_json": len(d), "created": a.get("create_date")}
                checks.append(entry)
                ratio = (cur / age) if (cur and age) else None
                say(f"   [{a['id']}] stage={entry['stage']}  stages_in_json={len(d)}  current_stage_value={cur}  age_since_created_s={age and int(age)}"
                    f"  value/age={ratio and round(ratio, 4)}  raw={json.dumps(d)[:160]}")
            report["duration_tracking"]["samples"] = checks
            report["duration_tracking"]["alerts_whose_json_contains_current_stage"] = withcur
            say(f"   alerts whose JSON has an entry for their current stage: {withcur} of {len(dur)}")
            say("   (value/age close to 1 means seconds; close to 1000 would mean milliseconds; a number below 1 for a one-stage alert means it is not counted up to now)")
        except DiscoveryError as exc:
            report["duration_tracking"]["readable"] = False
            report["limitations"].append(f"duration_tracking could not be read: {exc}")
            say(f"   NOT READABLE - {exc}")
    else:
        say("   the field does not exist on this server")
    cc: dict[str, int] = {}
    for a in alerts:
        k = f"company={label(a.get('company_id'))} team={label(a.get('team_id'))}"
        cc[k] = cc.get(k, 0) + 1
    report["company_team_counts"] = cc
    say("Alerts by company / team (this sample): " + json.dumps(cc))

    pick_ids = sorted({rid(a.get("picking_id")) for a in alerts if rid(a.get("picking_id"))})[:MAX_ROWS]
    types: dict[str, int] = {}
    if pick_ids:
        try:
            for p in reader.rows("stock.picking", [("id", "in", pick_ids)], usable(per_model, "stock.picking"), MAX_ROWS):
                key = f"{label(p.get('picking_type_id'))} [{p.get('picking_type_code')}]"
                types[key] = types.get(key, 0) + 1
            report["linked_receipt_operation_types"] = types
            say(f"Operation types of the receipts the alerts point to ({len(pick_ids)} receipts):")
            for k, n in sorted(types.items(), key=lambda kv: -kv[1]):
                say(f"   {n:>4}  {k}")
        except DiscoveryError as exc:
            report["limitations"].append(f"stock.picking: {exc}")
    say(f"Alerts with a receipt link: {sum(1 for a in alerts if rid(a.get('picking_id')))} of {len(alerts)}")

    sample = [a for a in alerts if a.get("stage_id")][:6]
    ids = [a["id"] for a in sample]
    changes: dict[int, list[dict]] = {i: [] for i in ids}
    history_ok = False
    if ids:
        try:
            msgs = [m for m in reader.rows("mail.message", [("model", "=", "quality.alert"), ("res_id", "in", ids)], list(SEARCH_READ_FIELDS["mail.message"]),
                                           MAX_ROWS, "id asc") if m.get("tracking_value_ids")]
            tv = sorted({t for m in msgs for t in (m.get("tracking_value_ids") or []) if isinstance(t, int)})[:MAX_ROWS]
            vals = {v["id"]: v for v in reader.rows("mail.tracking.value", [("id", "in", tv)], list(SEARCH_READ_FIELDS["mail.tracking.value"]), MAX_ROWS)} if tv else {}
            for m in msgs:
                for t in m.get("tracking_value_ids") or []:
                    v = vals.get(t)
                    if v:
                        changes.setdefault(m.get("res_id"), []).append({"time": m.get("date"), "field": label(v.get("field_id")),
                                                                         "from": v.get("old_value_char"), "to": v.get("new_value_char")})
            history_ok = True
            say("Stage-change history (mail.message + mail.tracking.value): READABLE")
        except DiscoveryError as exc:
            report["limitations"].append(f"stage-change history could not be read: {exc}")
            say(f"Stage-change history: NOT READABLE - {exc}")
        if not history_ok:
            try:
                for i in ids:
                    for v in reader.rows("mail.tracking.value", [("mail_message_id.model", "=", "quality.alert"), ("mail_message_id.res_id", "=", i)],
                                         list(SEARCH_READ_FIELDS["mail.tracking.value"]), 100, "id asc"):
                        changes[i].append({"time": v.get("create_date"), "field": label(v.get("field_id")), "from": v.get("old_value_char"), "to": v.get("new_value_char")})
                history_ok = True
                say("Stage-change history (tracking values read directly): READABLE")
            except DiscoveryError as exc:
                report["limitations"].append(f"mail.tracking.value direct: {exc}")
                say(f"Stage-change history (direct): NOT READABLE - {exc}")
    report["history_readable"] = history_ok
    report["samples"] = []
    for a in sample:
        stage_changes = [c for c in changes.get(a["id"], []) if str(c.get("field") or "").lower() in ("stage", "stage_id")]
        entry = {"id": a["id"], "name": str(a.get("name"))[:40], "stage": label(a.get("stage_id")), "receipt": label(a.get("picking_id")),
                 "create_date": a.get("create_date"), "write_date": a.get("write_date"), "date_assign": a.get("date_assign"),
                 "stage_changes": stage_changes}
        report["samples"].append(entry)
        say("")
        say(f"[{a['id']}] {entry['name']}  stage={entry['stage']}  receipt={entry['receipt']}")
        say(f"    created {entry['create_date']}   last write {entry['write_date']}   assigned {entry['date_assign']}")
        say(f"    stage changes recorded: {len(stage_changes) if history_ok else 'UNKNOWN (history could not be read)'}")
        for c in stage_changes:
            say(f"      {c['time']}  {c['from']} -> {c['to']}")
    n = sum(1 for e in report["samples"] if e["stage_changes"])
    say("")
    say(f"SUMMARY: {n} of {len(sample)} sampled alerts have a readable stage-change time." + ("" if history_ok else
        "  (NOT a finding: the history could not be read, so absence is unknown)"))
    return report


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Read-only investigation of Quality Alert stages and stage-entry times.")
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
    say("Reads       : field definitions; stage names; up to 200 alerts (ids, name, stage, dates, receipt link); stage-change times for 6 alerts")
    say("              (old/new stage name only). No message text, attachment, partner or user data.")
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
