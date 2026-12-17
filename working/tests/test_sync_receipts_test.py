"""scripts/odoo_test_http_receipts.py and scripts/sync_receipts_test.py, driven OFFLINE: a fake XML-RPC proxy stands in for Odoo TEST
and the database is in-memory SQLite. No socket is opened. These results say nothing about the live server."""
import copy
import io
import pickle
import sys
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import odoo_test_http as oth  # noqa: E402
import odoo_test_http_receipts as rr  # noqa: E402
import sync_receipts_test as sr  # noqa: E402

from app.models.sync import OdooRecord  # noqa: E402
from app.purchases import receipts as rc  # noqa: E402
from app.sync.approved_fields import RECEIPT_APPROVED_FIELDS, RECEIPT_DOMAIN_FILTERS  # noqa: E402
from app.sync.provider import ProviderError  # noqa: E402
from tests.auth_support import DB_URL, JWT_SECRET, make_engine  # noqa: E402
from tests.test_purchase_receipts import FIELD_META, MOVES, PICKINGS  # noqa: E402

KEY = "LIVE-KEY-ABC-123456"
ENV = {"DASHBOARD_JWT_SECRET": JWT_SECRET, "DASHBOARD_DEV_DATABASE_URL": DB_URL, "UNRELATED": "x"}
FILTER_P, FILTER_M = RECEIPT_DOMAIN_FILTERS["stock.picking"], RECEIPT_DOMAIN_FILTERS["stock.move"]


class FakeOdoo:
    def __init__(self):
        self.calls = []
        self.data = {"stock.picking": [p for p in PICKINGS if p["picking_type_code"] == "incoming"],
                     "stock.move": [m for m in MOVES if m["picking_id"] and m["picking_id"][0] in (101, 102, 104)]}

    def execute_kw(self, db, uid, secret, model, method, args, kwargs):
        self.calls.append((db, uid, model, method, args, kwargs))
        if method == "fields_get":
            return {f: {"string": f, "type": t, "relation": r, "store": True} for f, (t, r) in FIELD_META[model].items()}
        after = args[0][-1][2] if args[0] and args[0][-1][0] == "id" else 0
        rows = sorted((r for r in self.data[model] if r["id"] > after), key=lambda r: r["id"])[: kwargs["limit"]]
        return [{k: r[k] for k in kwargs["fields"] if k in r} for r in rows]


class Run:
    def __init__(self, monkeypatch, answers=None):
        self.fake = FakeOdoo()
        monkeypatch.setattr(oth, "_proxy", lambda path, timeout, max_bytes, factory: self.fake)
        self.engine = make_engine()
        self.engine.dispose = lambda: None
        self.out, self.err, self.events = io.StringIO(), io.StringIO(), []
        self.answers = list(answers if answers is not None else ["newera_staging", "7", "YES", sr.ACK_PHRASE])

    def input_fn(self, prompt):
        self.events.append("input")
        return self.answers.pop(0)

    def getpass_fn(self, prompt):
        self.events.append("getpass")
        return KEY

    def version_fn(self):
        self.events.append("version")
        return {"server_version": "17.0"}

    def go(self, argv=("--execute",)):
        return sr.main(list(argv), input_fn=self.input_fn, getpass_fn=self.getpass_fn, version_fn=self.version_fn,
                       engine_factory=lambda url: self.engine, environ=ENV, out=self.out, err=self.err, require_tty=False)

    def text(self):
        return self.out.getvalue() + self.err.getvalue()


# ======================================================================================= the reader
def good(model="stock.picking", extra=(), fields=None):
    f = RECEIPT_APPROVED_FIELDS[model]
    return [(FILTER_P if model == "stock.picking" else FILTER_M)[0:1] and [list(c) for c in (FILTER_P if model == "stock.picking" else FILTER_M)] + list(extra)], \
        {"fields": list(fields or f), "limit": 101, "order": "id asc"}


def test_the_reader_accepts_only_the_fixed_filter_and_an_id_cursor():
    for model in rr.MODELS:
        args, kw = good(model)
        assert rr.check_search_read(model, args, kw)[0][0][0] == RECEIPT_DOMAIN_FILTERS[model][0]
        args, kw = good(model, [["id", ">", 55]])
        assert rr.check_search_read(model, args, kw)[0][0][-1] == ["id", ">", 55]


@pytest.mark.parametrize("domain", [[], [["id", ">", 5]], [["picking_type_code", "=", "outgoing"]], [["picking_type_code", "in", ["incoming"]]],
                                    [["picking_type_code", "=", "incoming"], ["state", "=", "done"]],
                                    [["picking_type_code", "=", "incoming"], ["id", "<", 5]],
                                    [["picking_type_code", "=", "incoming"], ["id", ">", 5], ["id", ">", 6]],
                                    [["picking_type_code", "=", "incoming"], ["id", ">", True]],
                                    [["picking_type_code", "=", "incoming"], ["id", ">", -1]], "oops", None])
def test_other_picking_domains_are_refused(domain):
    _, kw = good()
    with pytest.raises(ProviderError):
        rr.check_search_read("stock.picking", [domain], kw)


@pytest.mark.parametrize("mut", [{"fields": ["id", "message_ids"]}, {"fields": []}, {"fields": ["id", "id"]}, {"limit": 502}, {"limit": 0},
                                 {"limit": True}, {"order": "write_date asc"}, {"extra": 1}])
def test_the_reader_refuses_unapproved_fields_orders_limits_and_options(mut):
    args, kw = good()
    kw = {**kw, **mut}
    if "extra" in mut:
        kw["context"] = {}
        kw.pop("extra")
    with pytest.raises(ProviderError):
        rr.check_search_read("stock.picking", args, kw)


def test_the_reader_has_no_other_model_or_method_and_hides_the_key(monkeypatch):
    fake = FakeOdoo()
    monkeypatch.setattr(oth, "_proxy", lambda *a: fake)
    r = rr.OdooTestHttpReceiptReader("db", KEY, 7)
    for model in ("stock.move.line", "purchase.order", "res.partner", "stock.picking.type", None, 5):
        with pytest.raises(ProviderError) as e:
            r.call(model, "fields_get", [], {"attributes": ["type"]})
        assert e.value.code == "model_not_allowed"
    for method in ("create", "write", "unlink", "read", "search", "button_validate", "action_confirm", "action_done", "search_count", None):
        with pytest.raises(ProviderError) as e:
            r.call("stock.picking", method, [[1]], {})
        assert e.value.code == "method_not_allowed"
    assert fake.calls == [] and KEY not in repr(r) + str(r)
    for dumper in (pickle.dumps, copy.copy, copy.deepcopy):
        with pytest.raises(TypeError):
            dumper(r)
    assert r.call("stock.picking", "fields_get", [], {"attributes": ["type", "string"]}) and fake.calls[0][3] == "fields_get"


# ======================================================================================= the script
def test_dry_run_prints_the_plan_and_touches_nothing(monkeypatch):
    s = Run(monkeypatch)
    assert s.go(argv=()) == 0
    assert s.events == [] and s.fake.calls == []
    t = s.text()
    assert "stock.picking" in t and "stock.move" in t and "picking_type_code" in t and "no prompts" in t and KEY not in t
    assert "delayed_count" in t and "Odoo writes : none" in t


def test_execute_syncs_receipts_then_products_and_the_dashboard_can_read_them(monkeypatch):
    s = Run(monkeypatch)
    assert s.go(argv=("--execute", "--page-size", "3")) == 0
    out = s.text()
    assert "stock.picking: SUCCESS" in out and "stock.move: SUCCESS" in out and "ACTUAL Odoo TEST execution" in out
    assert "Incoming receipts stored (any Delay Count)      : 7" in out
    assert "Delayed (>5) 6: delayed 2, highly delayed 2, critically delayed 2" in out
    assert "of which open (shown by default) 4, completed 1, cancelled 1, draft 0" in out
    assert "Products cached for those receipts                : 5" in out
    assert KEY not in out and "WH/IN" not in out and "Alpha" not in out                       # counts only
    assert s.events == ["input", "input", "input", "input", "version", "getpass"]            # the key is asked last
    assert {(c[2], c[3]) for c in s.fake.calls} == {("stock.picking", "fields_get"), ("stock.picking", "search_read"),
                                                    ("stock.move", "fields_get"), ("stock.move", "search_read")}
    assert [c[2] for c in s.fake.calls if c[3] == "fields_get"] == ["stock.picking", "stock.move"]
    for c in s.fake.calls:
        if c[3] == "search_read":
            assert c[4][0][0] == (FILTER_P if c[2] == "stock.picking" else FILTER_M)[0] and c[5]["order"] == "id asc" and c[5]["limit"] == 4
            assert set(c[5]["fields"]) == set(RECEIPT_APPROVED_FIELDS[c[2]])
    with Session(s.engine) as ses:
        stored = ses.scalars(select(OdooRecord).where(OdooRecord.model == "stock.picking")).all()
        assert {r.odoo_id for r in stored} == {101, 102, 103, 104, 105, 106, 107, 110, 111, 112, 113}      # incoming only: 108 and 109 never arrive
        assert all(set(r.data) <= set(RECEIPT_APPROVED_FIELDS["stock.picking"]) for r in stored)


def test_a_second_run_updates_in_place_without_duplicates(monkeypatch):
    s = Run(monkeypatch)
    assert s.go() == 0
    s.answers = ["newera_staging", "7", "YES", sr.ACK_PHRASE]
    s.out = io.StringIO()
    assert s.go() == 0
    assert "inserted 0, updated" in s.out.getvalue()
    with Session(s.engine) as ses:
        rows = ses.scalars(select(OdooRecord).where(OdooRecord.model == "stock.picking")).all()
        assert len({r.odoo_id for r in rows}) == len(rows)


@pytest.mark.parametrize("answers", [["wrong_db"], ["newera_staging", "7", "no"], ["newera_staging", "7", "YES", "i accept"]])
def test_nothing_is_sent_without_the_exact_database_confirmation_and_risk_phrase(monkeypatch, answers):
    s = Run(monkeypatch, answers)
    assert s.go() != 0 and s.fake.calls == [] and "getpass" not in s.events and "version" not in s.events


def test_the_script_cannot_be_pointed_at_other_models_or_filters():
    src = (ROOT / "scripts" / "sync_receipts_test.py").read_text() + (ROOT / "scripts" / "odoo_test_http_receipts.py").read_text()
    for banned in ("purchase.order\"", "button_validate(", "action_confirm(", "action_done(", ".create(", ".write(", ".unlink(", "os.environ[",
                   "open(", "pgpass"):
        assert banned not in src, banned
    assert sr.RECEIPT_MODELS == ("stock.picking", "stock.move")
