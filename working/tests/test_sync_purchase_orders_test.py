"""scripts/sync_purchase_orders_test.py, driven end to end OFFLINE: a fake XML-RPC proxy stands in for Odoo TEST, the database is
in-memory SQLite. No socket is opened and no real Odoo is contacted. These results say nothing about the live server."""
import io
import re
import sys
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import odoo_test_http as oth  # noqa: E402
import odoo_test_http_read as rd  # noqa: E402
import sync_purchase_orders_test as sp  # noqa: E402

from app.models.sync import OdooRecord, SyncRun  # noqa: E402
from app.sync.provider import ProviderError  # noqa: E402
from tests.auth_support import DB_URL, JWT_SECRET, Clock, make_engine  # noqa: E402
from tests.purchase_support import WEB_BASE  # noqa: E402

KEY = "LIVE-KEY-ABC-123456"
ENV = {"DASHBOARD_JWT_SECRET": JWT_SECRET, "DASHBOARD_DEV_DATABASE_URL": DB_URL, "DASHBOARD_ODOO_WEB_URL": "http://192.168.1.4:8080",
       "UNRELATED": "x"}
FIELD_TYPES = {"id": ("integer", None), "name": ("char", None), "partner_id": ("many2one", "res.partner"),
               "date_order": ("datetime", None), "date_planned": ("datetime", None), "user_id": ("many2one", "res.users"),
               "state": ("selection", None), "amount_total": ("monetary", None), "currency_id": ("many2one", "res.currency"),
               "write_date": ("datetime", None)}
STATES = ["draft", "sent", "to approve", "purchase", "done", "cancel"]


def make_rows(n):
    rows = []
    for i in range(1, n + 1):
        rows.append({"id": i, "name": f"P{i:05d}", "partner_id": [100 + i % 5, f"Supplier {i % 5}"], "date_order": f"2026-11-{1 + i % 28:02d} 08:00:00",
                     "date_planned": False, "user_id": [5, "Buyer"] if i % 3 else False, "state": STATES[i % 6], "amount_total": float(i),
                     "currency_id": [2, "USD"], "write_date": "2026-12-01 10:00:00"})
    return rows


class FakeOdoo:
    def __init__(self, rows, fail_on_search=None):
        self.rows, self.calls, self.fail_on_search, self.searches = rows, [], fail_on_search, 0

    def execute_kw(self, db, uid, secret, model, method, args, kwargs):
        self.calls.append((db, uid, model, method, args, kwargs))
        if method == "fields_get":
            return {f: {"string": f, "type": t, "relation": r, "store": True} for f, (t, r) in FIELD_TYPES.items()}
        self.searches += 1
        if self.fail_on_search == self.searches:
            raise ConnectionError(f"boom {secret}")
        after = args[0][0][2] if args[0] else 0
        out = [{k: r[k] for k in kwargs["fields"]} for r in self.rows if r["id"] > after]
        return out[: kwargs["limit"]]


class Session_:
    def __init__(self, monkeypatch, rows, fail_on_search=None, uid="7", answers=None, preflight_error=None):
        self.fake = FakeOdoo(rows, fail_on_search)
        monkeypatch.setattr(oth, "_proxy", lambda path, timeout, max_bytes, factory: self.fake)
        self.engine = make_engine()
        self.engine.dispose = lambda: None  # the script disposes its engine; an in-memory database would vanish with it
        self.out, self.err = io.StringIO(), io.StringIO()
        self.events = []
        self.answers = list(answers if answers is not None else ["newera_staging", uid, "YES", sp.ACK_PHRASE])
        self.preflight_error = preflight_error
        self.keys_asked = 0

    def input_fn(self, prompt):
        self.events.append("input")
        return self.answers.pop(0)

    def getpass_fn(self, prompt):
        self.events.append("getpass")
        self.keys_asked += 1
        return KEY

    def version_fn(self):
        self.events.append("version")
        if self.preflight_error:
            raise self.preflight_error
        return {"server_version": "17.0"}

    def run(self, argv=("--execute",), environ=None, engine_factory=None, **kw):
        return sp.main(list(argv), input_fn=self.input_fn, getpass_fn=self.getpass_fn, version_fn=self.version_fn,
                       engine_factory=engine_factory or (lambda url: self.engine), environ=ENV if environ is None else environ,
                       out=self.out, err=self.err, require_tty=False, **kw)

    def stored(self):
        with Session(self.engine) as s:
            return sorted(s.scalars(select(OdooRecord.odoo_id).where(OdooRecord.model == "purchase.order")))

    def text(self):
        return self.out.getvalue() + self.err.getvalue()


def test_dry_run_prints_the_plan_and_touches_nothing(monkeypatch):
    s = Session_(monkeypatch, make_rows(5))
    assert s.run(argv=()) == 0
    assert s.events == [] and s.fake.calls == [] and s.stored() == []
    assert "newera_staging" in s.text() and "no prompts" in s.text() and KEY not in s.text()


def test_execute_syncs_250_orders_in_three_batches_with_a_complete_status(monkeypatch):
    s = Session_(monkeypatch, make_rows(250))
    assert s.run(argv=("--execute", "--page-size", "100")) == 0
    out = s.text()
    assert s.stored() == list(range(1, 251))
    assert "Status                              : SUCCESS" in out
    assert re.search(r"Batches.*: 3 ", out) and "fetched             : 250" in out and "inserted 250, updated 0" in out
    assert "Open-in-Odoo links that can be generated           : 250 of 250" in out
    assert "http://192.168.1.4:8080/web#id=1&model=purchase.order&view_type=form" in out
    assert "ACTUAL Odoo TEST execution" in out
    assert KEY not in out and "Supplier" not in out and "P00001" not in out
    assert s.events == ["input", "input", "input", "input", "version", "getpass"]  # the key is asked for last, after the preflight


def test_only_purchase_order_search_read_with_approved_fields_and_one_fields_get(monkeypatch):
    s = Session_(monkeypatch, make_rows(120))
    assert s.run(argv=("--execute", "--page-size", "50")) == 0
    methods = [c[3] for c in s.fake.calls]
    assert methods.count("fields_get") == 1 and set(methods) == {"fields_get", "search_read"}
    assert {c[2] for c in s.fake.calls} == {"purchase.order"} and {(c[0], c[1]) for c in s.fake.calls} == {("newera_staging", 7)}
    for c in s.fake.calls:
        if c[3] == "search_read":
            assert set(c[5]) == {"fields", "limit", "order"} and c[5]["order"] == "id asc" and c[5]["limit"] == 51
            assert set(c[5]["fields"]) == set(rd.APPROVED)
            assert c[4] in ([[]], [[["id", ">", c[4][0][0][2]]]]) if c[4][0] else c[4] == [[]]


def test_rerun_is_idempotent_and_updates_in_place(monkeypatch):
    s = Session_(monkeypatch, make_rows(30))
    assert s.run() == 0
    s.answers = ["newera_staging", "7", "YES", sp.ACK_PHRASE]
    s.fake.rows[3]["state"] = "cancel"
    s.out = io.StringIO()
    assert s.run() == 0
    assert s.stored() == list(range(1, 31))
    assert "inserted 0, updated 30" in s.out.getvalue()
    with Session(s.engine) as ses:
        assert ses.scalars(select(OdooRecord).where(OdooRecord.odoo_id == 4)).one().data["state"] == "cancel"
        assert ses.scalars(select(SyncRun)).all()[-1].status == "success"


def test_cap_of_records_is_partial_never_success(monkeypatch):
    monkeypatch.setattr(sp, "MAX_RECORDS", 120)
    s = Session_(monkeypatch, make_rows(250))
    assert s.run(argv=("--execute", "--page-size", "100")) != 0
    assert "NOT a complete synchronisation" in s.text() and "Status                              : SUCCESS" not in s.text()
    with Session(s.engine) as ses:
        assert ses.scalars(select(SyncRun)).all()[-1].status != "success"


def test_error_midway_is_failed_keeps_earlier_pages_and_hides_the_key(monkeypatch):
    s = Session_(monkeypatch, make_rows(250), fail_on_search=2)
    assert s.run(argv=("--execute", "--page-size", "100")) != 0
    out = s.text()
    assert KEY not in out and "boom" not in out
    with Session(s.engine) as ses:
        run = ses.scalars(select(SyncRun)).all()[-1]
        assert run.status == "failed"
    assert s.stored() == list(range(1, 101))  # first page committed, second never stored


@pytest.mark.parametrize("answers", [["wrong_db"], ["newera_production"], ["newera_staging", "7", "yes"], ["newera_staging", "7", "YES", "i accept"],
                                     ["newera_staging", "abc", "x", "y"]])
def test_wrong_confirmations_stop_before_any_network_or_key(monkeypatch, answers):
    s = Session_(monkeypatch, make_rows(5), answers=answers)
    assert s.run() != 0
    assert s.keys_asked == 0 and s.fake.calls == [] and "version" not in s.events and s.stored() == []


def test_preflight_failure_means_no_key_is_requested(monkeypatch):
    s = Session_(monkeypatch, make_rows(5), preflight_error=ProviderError("unreachable", "no route"))
    assert s.run() != 0
    assert s.keys_asked == 0 and s.fake.calls == [] and "no API key" in s.text() and "no route" in s.text()


def test_database_not_ready_stops_before_any_prompt(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool
    s = Session_(monkeypatch, make_rows(5))
    empty = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    assert s.run(engine_factory=lambda url: empty) != 0
    assert s.events == [] and "migrations" in s.err.getvalue()


@pytest.mark.parametrize("env", [{}, {"DASHBOARD_JWT_SECRET": JWT_SECRET}, {**ENV, "DASHBOARD_DEV_DATABASE_URL": "postgresql+psycopg://u:pw@db.example.com/x"},
                                 {**ENV, "DASHBOARD_ENV": "production"}])
def test_missing_or_unsafe_configuration_stops_before_any_prompt(monkeypatch, env):
    s = Session_(monkeypatch, make_rows(5))
    assert s.run(environ=env) != 0
    assert s.events == [] and s.fake.calls == [] and KEY not in s.text()


def test_without_the_web_url_no_links_are_reported_but_the_sync_still_works(monkeypatch):
    s = Session_(monkeypatch, make_rows(10))
    env = {k: v for k, v in ENV.items() if k != "DASHBOARD_ODOO_WEB_URL"}
    assert s.run(environ=env) == 0
    assert "0 of 10" in s.text() and "DASHBOARD_ODOO_WEB_URL is not set" in s.text() and len(s.stored()) == 10


@pytest.mark.parametrize("argv", [("--execute", "--page-size", "0"), ("--execute", "--page-size", "201"), ("--bogus",)])
def test_bad_options_are_usage_errors(monkeypatch, argv):
    s = Session_(monkeypatch, make_rows(5))
    assert s.run(argv=argv) == sp.EXIT_USAGE and s.events == []


def test_non_interactive_terminal_is_refused(monkeypatch):
    s = Session_(monkeypatch, make_rows(5))
    rc = sp.main(["--execute"], input_fn=s.input_fn, getpass_fn=s.getpass_fn, version_fn=s.version_fn, engine_factory=lambda u: s.engine,
                 environ=ENV, out=s.out, err=s.err, require_tty=True)
    assert rc != 0 and s.events == []


def test_extra_fields_returned_by_odoo_are_never_stored(monkeypatch):
    rows = make_rows(3)
    s = Session_(monkeypatch, rows)
    orig = s.fake.execute_kw
    def leaky(db, uid, secret, model, method, args, kwargs):
        res = orig(db, uid, secret, model, method, args, kwargs)
        if method == "search_read":
            for r in res:
                r["notes"] = "SECRET-NOTE"
                r["message_ids"] = [1]
        return res
    s.fake.execute_kw = leaky
    s.run()
    with Session(s.engine) as ses:
        for rec in ses.scalars(select(OdooRecord)):
            assert set(rec.data) <= set(rd.APPROVED) and "SECRET-NOTE" not in str(rec.data)


def test_synced_rows_appear_in_the_purchase_api_with_correct_links(monkeypatch):
    from tests.purchase_support import PurchaseEnv
    s = Session_(monkeypatch, make_rows(12))
    assert s.run() == 0
    env = PurchaseEnv(web_base="http://192.168.1.4:8080", rows=[])
    with Session(s.engine) as src, Session(env.engine) as dst:
        for r in src.scalars(select(OdooRecord)):
            dst.add(OdooRecord(source_environment=r.source_environment, model=r.model, odoo_id=r.odoo_id, data=r.data,
                               odoo_write_date=r.odoo_write_date, first_seen_at=r.first_seen_at, last_synced_at=r.last_synced_at))
        dst.commit()
    body = env.get("/purchases", who="admin.one", page_size=100).json()
    items = body["items"]
    assert len(items) == 12
    for it in items:
        assert it["record_url"] == f"http://192.168.1.4:8080/web#id={it['id']}&model=purchase.order&view_type=form"


def test_source_has_no_secret_or_write_paths():
    code = re.sub(r'"""[\s\S]*?"""', "", (ROOT / "scripts" / "sync_purchase_orders_test.py").read_text())
    assert not re.search(r"\.env\b", code)
    assert "getenv" not in code and code.count("os.environ") == 1  # only the DASHBOARD_* filter reads the environment
    for banned in ("open(", "subprocess", "import requests", "urllib", "socket", "https://", ".create(", ".write(", ".unlink(",
                   "schedule", "threading", "print(secret", "print(KEY"):
        assert banned not in code, banned
