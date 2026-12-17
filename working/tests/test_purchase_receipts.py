"""Delayed Goods Receipts: backend (cache rows -> service -> API) and the receipt sync path. Offline: the real FastAPI app on
in-memory SQLite, a fake Odoo transport, invented data. Nothing here contacts Odoo."""
import json
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.auth.roles import Department, Role
from app.auth.scope import DepartmentScope, scoped_odoo_records, scoped_receipt_records
from app.models.sync import OdooRecord
from app.purchases import receipts as rc
from app.purchases.links import build_receipt_url
from app.sync import approved_fields as af
from app.sync.odoo_provider import OdooReadOnlyProvider
from app.sync.provider import FieldInfo, ProviderError
from app.sync.service import SyncService
from tests.auth_support import fast_hasher  # noqa: F401
from tests.purchase_support import ROWS, WEB_BASE, PurchaseEnv

ROOT = Path(__file__).resolve().parents[1]
A, B, G = [10, "Alpha Ltd"], [11, "Beta GmbH"], [12, "Gamma SA"]
ANNA, BEN = [5, "Buyer Anna"], [6, "Buyer Ben"]
TYPE_IN, TYPE_INT = [1, "Receipts"], [2, "Internal Transfers"]
DEST = [8, "WH/Stock"]
ALLOWED_USERS = ["admin.one", "mgr.one", "purchase.user"]
DENIED_USERS = ["quality.user", "project.user", "maintenance.user", "helpdesk.user"]
RECEIPT_KEYS = {"id", "number", "delay_count", "alert_level", "alert_label", "state", "state_label", "is_open", "state_group", "scheduled_date",
                "date_done", "created", "origin", "picking_type", "supplier", "destination", "responsible", "purchase_order", "record_url"}


def pick(pid, name, state, delay, partner=A, user=ANNA, po=False, scheduled=False, code="incoming", ptype=TYPE_IN, **extra):
    d = {"id": pid, "name": name, "state": state, "delayed_count": delay, "scheduled_date": scheduled, "date_done": False,
         "create_date": "2026-11-20 06:00:00", "origin": f"SRC-{pid}", "picking_type_id": ptype, "picking_type_code": code,
         "partner_id": partner, "location_dest_id": DEST, "user_id": user, "purchase_id": po, "write_date": f"2026-12-14 09:{pid % 60:02d}:00"}
    d.update(extra)
    return d


def mv(mid, picking, product, uom, ordered, qty, po_line=False):
    return {"id": mid, "picking_id": picking, "product_id": product, "product_uom": uom, "product_uom_qty": ordered, "quantity": qty,
            "purchase_line_id": po_line}


KG, UNIT = [3, "kg"], [1, "Units"]
PICKINGS = [
    pick(101, "WH/IN/00101", "assigned", 6, A, ANNA, [4, "P004"], "2026-12-10 20:00:00"),        # 11 Dec 01:30 IST
    pick(102, "WH/IN/00102", "assigned", 5, B, BEN, [3, "P003"], "2026-12-11 08:00:00"),         # exactly 5: not an alert
    pick(103, "WH/IN/00103", "confirmed", 10, A, ANNA, False, "2026-12-12 05:00:00"),
    pick(104, "WH/IN/00104", "confirmed", 11, B, BEN, [2, "P002"], "2026-12-13 10:00:00"),
    pick(105, "WH/IN/00105", "done", 15, G, ANNA, [6, "P006"], "2026-12-14 10:00:00", date_done="2026-12-15 10:00:00"),
    pick(106, "WH/IN/00106", "assigned", 16, False, False, False, False),                       # no supplier, buyer, PO or date
    pick(107, "WH/IN/00107", "cancel", 20, B, BEN, [999, "P999"], "2026-12-20 10:00:00"),       # PO not in the cache
    pick(108, "WH/INT/00108", "assigned", 30, A, ANNA, False, "2026-12-10 10:00:00", code="internal", ptype=TYPE_INT),
    pick(109, "WH/OUT/00109", "assigned", 30, A, ANNA, False, "2026-12-10 10:00:00", code="outgoing", ptype=[3, "Delivery Orders"]),
    pick(110, "WH/IN/00110", "assigned", False),                                                 # Delay Count empty
    {**pick(111, "WH/IN/00111", "assigned", 9), "delayed_count": None},
    pick(112, "WH/IN/00112", "assigned", "7"),                                                   # text, not a whole number
    pick(113, "WH/IN/00113", "assigned", True),                                                  # boolean, not a number
]
del PICKINGS[10]["delayed_count"]
MOVES = [
    mv(1, [101, "WH/IN/00101"], [20, "Bolt"], UNIT, 10.0, 4.0, [70, "line"]),
    mv(2, [101, "WH/IN/00101"], [21, "Oil"], KG, 5.0, 8.0),                                       # received more than ordered
    mv(3, [101, "WH/IN/00101"], False, False, 2.0, 0.0),                                          # no product, no unit
    mv(4, [102, "WH/IN/00102"], [20, "Bolt"], UNIT, 1.0, 0.0),                                    # receipt is not an alert
    mv(5, False, [20, "Bolt"], UNIT, 1.0, 0.0),                                                   # no receipt
    mv(6, [104, "WH/IN/00104"], [22, "Nut"], UNIT, "12.50", "2.25"),
    mv(7, [104, "WH/IN/00104"], [23, "Washer"], UNIT, 3, False),                                  # received unknown
    mv(8, [105, "WH/IN/00105"], [20, "Bolt"], UNIT, 10.0, 4.0),                                   # 105 is DONE: the quantity is real
    mv(9, [105, "WH/IN/00105"], [21, "Oil"], KG, 5.0, 8.0),                                       # received more than ordered
    mv(10, [105, "WH/IN/00105"], [22, "Nut"], UNIT, "12.50", "2.25"),
    mv(11, [105, "WH/IN/00105"], [23, "Washer"], UNIT, 3, False),                                 # received unknown
    mv(12, [105, "WH/IN/00105"], [24, "Gasket"], UNIT, False, 2.0),                               # demand unknown
]


def seed(engine, clock, pickings=PICKINGS, moves=MOVES, replace=True):
    with Session(engine) as s:
        if replace:
            for r in s.scalars(select(OdooRecord).where(OdooRecord.model.in_(["stock.picking", "stock.move"]))):
                s.delete(r)
        for model, rows in (("stock.picking", pickings), ("stock.move", moves)):
            for d in rows:
                s.add(OdooRecord(source_environment="TEST", model=model, odoo_id=d["id"], data=d, odoo_write_date=d.get("write_date"),
                                 first_seen_at=clock(), last_synced_at=clock()))
        s.commit()


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv(rows=ROWS)
    seed(e.engine, e.clock)
    e.get_default = e.get                                    # the real default: open receipts only (used by the open-view tests)
    plain = e.get

    def get_all_states(path, who="mgr.one", **params):      # the older tests are about filters, sorting, paging...: they look at every state
        if path in ("/purchases/receipts", "/purchases/receipts/summary") and "view" not in params and "state" not in params:
            params["view"] = "all"
        return plain(path, who, **params)
    e.get = get_all_states
    yield e
    e.engine.dispose()


def ids(r):
    assert r.status_code == 200, r.text
    return [i["id"] for i in r.json()["items"]]


# ======================================================================================= the exact field and the alert levels
def test_the_delay_count_is_the_odoo_field_delayed_count_and_nothing_is_calculated_from_dates():
    assert "delayed_count" in af.RECEIPT_APPROVED_FIELDS["stock.picking"] and "delay_count" not in af.RECEIPT_APPROVED_FIELDS["stock.picking"]
    src = (ROOT / "app/purchases/receipts.py").read_text()
    assert 'd.get("delayed_count")' in src and "scheduled" not in src.split("def alert_level")[1].split("@dataclass")[0]


@pytest.mark.parametrize("count, level", [(0, None), (5, None), (6, "delayed"), (10, "delayed"), (11, "highly_delayed"),
                                          (15, "highly_delayed"), (16, "critically_delayed"), (500, "critically_delayed"),
                                          (None, None), (True, None), ("9", None), (6.0, None)])
def test_alert_level_boundaries(count, level):
    assert rc.alert_level(count) == level


def test_threshold_five_does_not_qualify_and_six_does(env):
    got = ids(env.get("/purchases/receipts"))
    assert 102 not in got and 101 in got and rc.THRESHOLD_DELAYED == 5


# ======================================================================================= which rows count as receipts
def test_only_incoming_receipts_with_a_whole_number_delay_count_above_five_are_served(env):
    assert ids(env.get("/purchases/receipts", page_size=100)) == [107, 106, 105, 104, 103, 101]
    meta = env.get("/purchases/receipts/summary").json()["meta"]
    assert meta["incoming_receipts_cached"] == 7 and meta["rows_without_usable_delay_count"] == 6    # 102..107 incoming; 108,109,110..113
    for hidden in (108, 109, 110, 111, 112, 113):
        assert env.get(f"/purchases/receipts/{hidden}").status_code == 404


def test_summary_counts_each_receipt_in_one_band_only(env):
    s = env.get("/purchases/receipts/summary").json()
    assert {k: s[k] for k in ("total", "delayed", "highly_delayed", "critically_delayed", "more_than_10", "more_than_15", "open", "closed")} == {
        "total": 6, "delayed": 2, "highly_delayed": 2, "critically_delayed": 2, "more_than_10": 4, "more_than_15": 2, "open": 4, "closed": 2}
    assert s["delayed"] + s["highly_delayed"] + s["critically_delayed"] == s["total"]            # 17 is never counted three times
    assert s["meta"]["delay_count_source"].endswith("(not calculated)") and s["meta"]["threshold"] == 5


def test_a_count_of_seventeen_belongs_only_to_the_highest_band():
    one = rc.Receipt(1, "X", 17, "assigned", None, None, None, None, None, None, None, None, None)
    got = rc.summarize([one])
    assert {k: got[k] for k in ("total", "delayed", "highly_delayed", "critically_delayed", "open", "closed", "more_than_10", "more_than_15")} == {
        "total": 1, "delayed": 0, "highly_delayed": 0, "critically_delayed": 1, "open": 1, "closed": 0, "more_than_10": 1, "more_than_15": 1}


# ======================================================================================= filters, sorting, pagination
def test_default_order_is_the_highest_delay_first(env):
    items = env.get("/purchases/receipts", page_size=100).json()["items"]
    assert [i["delay_count"] for i in items] == [20, 16, 15, 11, 10, 6]
    assert [i["alert_level"] for i in items] == ["critically_delayed", "critically_delayed", "highly_delayed", "highly_delayed",
                                                 "delayed", "delayed"]
    assert [i["alert_label"] for i in items][:3] == ["Critically Delayed", "Critically Delayed", "Highly Delayed"]


@pytest.mark.parametrize("min_delay, expect", [(5, [107, 106, 105, 104, 103, 101]), (10, [107, 106, 105, 104]), (15, [107, 106])])
def test_the_greater_than_five_ten_fifteen_filters(env, min_delay, expect):
    assert ids(env.get("/purchases/receipts", min_delay=min_delay, page_size=100)) == expect


@pytest.mark.parametrize("level, expect", [("delayed", [103, 101]), ("highly_delayed", [105, 104]), ("critically_delayed", [107, 106])])
def test_alert_level_filter_is_an_exact_band(env, level, expect):
    assert ids(env.get("/purchases/receipts", level=level)) == expect


@pytest.mark.parametrize("state, expect", [("open", [106, 104, 103, 101]), ("assigned", [106, 101]), ("confirmed", [104, 103]),
                                           ("done", [105]), ("cancel", [107]), ("draft", []), ("waiting", [])])
def test_receipt_state_filters_include_cancelled_and_completed_receipts(env, state, expect):
    assert ids(env.get("/purchases/receipts", state=state)) == expect


def test_supplier_filter_and_receipts_without_a_supplier(env):
    assert ids(env.get("/purchases/receipts", supplier_id=11)) == [107, 104]
    assert ids(env.get("/purchases/receipts", supplier_id=10)) == [103, 101]
    assert ids(env.get("/purchases/receipts", supplier_id=99)) == []
    assert 106 in ids(env.get("/purchases/receipts", page_size=100))
    opts = env.get("/purchases/receipts/options").json()
    assert opts["suppliers"] == [{"id": 10, "name": "Alpha Ltd"}, {"id": 11, "name": "Beta GmbH"}, {"id": 12, "name": "Gamma SA"}]
    assert {o["state"]: o["count"] for o in opts["states"]} == {"assigned": 2, "confirmed": 2, "done": 1, "cancel": 1}


def test_scheduled_date_range_uses_the_business_day_in_india_and_skips_receipts_without_a_date(env):
    assert ids(env.get("/purchases/receipts", scheduled_from="2026-12-11", scheduled_to="2026-12-11")) == [101]   # 20:00 UTC = next day IST
    assert ids(env.get("/purchases/receipts", scheduled_from="2026-12-10", scheduled_to="2026-12-10")) == []
    assert ids(env.get("/purchases/receipts", scheduled_from="2026-12-11", scheduled_to="2026-12-12")) == [103, 101]
    assert ids(env.get("/purchases/receipts", scheduled_from="2026-12-14")) == [107, 105]
    assert 106 not in ids(env.get("/purchases/receipts", scheduled_from="2000-01-01", page_size=100))
    assert env.get("/purchases/receipts", scheduled_from="2026-12-14", scheduled_to="2026-12-01").status_code == 422


def test_purchase_order_filters_by_id_and_by_number_text(env):
    assert ids(env.get("/purchases/receipts", purchase_id=4)) == [101]
    assert ids(env.get("/purchases/receipts", purchase_order="p999")) == [107]
    assert ids(env.get("/purchases/receipts", purchase_order="P00")) == [105, 104, 101]
    assert ids(env.get("/purchases/receipts", purchase_id=77)) == []


def test_search_matches_the_receipt_number_or_source_document_and_filters_combine(env):
    assert ids(env.get("/purchases/receipts", search="wh/in/00106")) == [106]
    assert ids(env.get("/purchases/receipts", search="SRC-104")) == [104]
    assert ids(env.get("/purchases/receipts", min_delay=10, state="open", supplier_id=11)) == [104]


def test_pagination_is_done_on_the_server(env):
    seen = []
    for page in (1, 2, 3):
        body = env.get("/purchases/receipts", page=page, page_size=2).json()
        assert body["total"] == 6 and body["pages"] == 3 and body["page"] == page and len(body["items"]) == 2
        seen += [i["id"] for i in body["items"]]
    assert seen == [107, 106, 105, 104, 103, 101]
    assert env.get("/purchases/receipts", page=4, page_size=2).json()["items"] == []


@pytest.mark.parametrize("sort, direction, expect", [
    ("number", "asc", [101, 103, 104, 105, 106, 107]), ("delay_count", "asc", [101, 103, 104, 105, 106, 107]),
    ("scheduled_date", "asc", [101, 103, 104, 105, 107, 106]), ("scheduled_date", "desc", [107, 105, 104, 103, 101, 106]),
    ("supplier", "asc", [101, 103, 104, 107, 105, 106]), ("supplier", "desc", [105, 107, 104, 103, 101, 106]),
    ("purchase_order", "asc", [104, 101, 105, 107, 103, 106]), ("state", "asc", [107, 105, 101, 106, 103, 104]),
    ("responsible", "asc", [101, 103, 105, 104, 107, 106])])
def test_sorting_puts_empty_values_last_in_both_directions(env, sort, direction, expect):
    assert ids(env.get("/purchases/receipts", sort=sort, direction=direction, page_size=100)) == expect


@pytest.mark.parametrize("params", [{"min_delay": 7}, {"min_delay": 0}, {"level": "late"}, {"state": "ready"}, {"sort": "write_date"},
                                    {"page": 0}, {"page_size": 101}, {"page_size": 0}, {"supplier_id": 0}, {"purchase_id": -1},
                                    {"scheduled_from": "not-a-date"}, {"direction": "up"}])
def test_bad_parameters_are_rejected(env, params):
    assert env.get("/purchases/receipts", **params).status_code == 422


# ======================================================================================= detail
def test_receipt_detail_shows_the_receipt_the_products_and_the_related_order(env):
    body = env.get("/purchases/receipts/101").json()
    r = body["receipt"]
    assert set(r) == RECEIPT_KEYS
    assert (r["number"], r["delay_count"], r["state"], r["state_label"], r["alert_level"]) == ("WH/IN/00101", 6, "assigned", "Ready", "delayed")
    assert r["scheduled_date"] == "2026-12-10T20:00:00Z" and r["created"] == "2026-11-20T06:00:00Z" and r["date_done"] is None
    assert r["origin"] == "SRC-101" and r["picking_type"] == {"id": 1, "name": "Receipts"} and r["destination"] == {"id": 8, "name": "WH/Stock"}
    assert r["supplier"]["name"] == "Alpha Ltd" and r["responsible"]["name"] == "Buyer Anna"
    assert r["record_url"] == f"{WEB_BASE}/web#id=101&model=stock.picking&view_type=form"
    po = body["purchase_order"]
    assert po["number"] == "P004" and po["supplier"]["name"] == "Beta GmbH" and po["buyer"]["name"] == "Buyer Ben"
    assert po["state"] == "purchase" and po["state_label"] == "Purchase Order" and po["order_date"].startswith("2026-12-04")
    assert po["record_url"] == f"{WEB_BASE}/web#id=4&model=purchase.order&view_type=form"
    assert body["purchase_order_note"] is None
    assert any("not calculated from dates" in n for n in body["notes"]) and any("CALCULATED" in n for n in body["notes"])
    assert body["meta"]["delay_count_source"].startswith("Odoo field stock.picking.delayed_count")


def test_product_quantities_remaining_is_calculated_never_negative_and_units_are_not_mixed(env):
    products = {p["id"]: p for p in env.get("/purchases/receipts/101").json()["products"]}
    assert set(products) == {1, 2, 3}                                                            # moves of other receipts never leak in
    assert (products[1]["ordered"], products[1]["received"], products[1]["remaining"]) == ("10", None, "10")     # receipt 101 is Ready
    assert products[1]["unit"] == {"id": 1, "name": "Units"} and products[1]["remaining_is_calculated"] is True
    assert (products[2]["ordered"], products[2]["received"], products[2]["remaining"]) == ("5", None, "5")      # Ready: nothing received yet
    assert products[2]["unit"]["name"] == "kg"
    assert products[3]["product"] is None and products[3]["unit"] is None and products[3]["remaining"] == "2"
    p104 = {p["id"]: p for p in env.get("/purchases/receipts/104").json()["products"]}                # 104 is Waiting (not done)
    assert (p104[6]["ordered"], p104[6]["received"], p104[6]["remaining"]) == ("12.5", None, "12.5")
    assert (p104[7]["ordered"], p104[7]["received"], p104[7]["remaining"]) == ("3", None, "3")


def test_detail_handles_a_missing_purchase_order_and_one_that_is_not_cached(env):
    none = env.get("/purchases/receipts/103").json()
    assert none["purchase_order"] is None and "no related purchase order" in none["purchase_order_note"] and none["products"] == []
    assert any("No products" in n for n in none["notes"])
    gone = env.get("/purchases/receipts/107").json()
    assert gone["purchase_order"] is None and "not in the synchronised cache" in gone["purchase_order_note"]
    assert gone["receipt"]["purchase_order"] == {"id": 999, "name": "P999"} and gone["receipt"]["state_label"] == "Cancelled"
    bare = env.get("/purchases/receipts/106").json()["receipt"]
    assert bare["supplier"] is None and bare["responsible"] is None and bare["scheduled_date"] is None and bare["purchase_order"] is None


def test_completed_receipt_detail_shows_the_completion_date(env):
    r = env.get("/purchases/receipts/105").json()["receipt"]
    assert r["state_label"] == "Done" and r["date_done"] == "2026-12-15T10:00:00Z" and r["is_open"] is False


@pytest.mark.parametrize("rid, code", [(102, 404), (108, 404), (109, 404), (9999, 404), (0, 422), (-3, 422), (2_147_483_648, 422)])
def test_detail_only_for_receipts_above_the_threshold(env, rid, code):
    assert env.get(f"/purchases/receipts/{rid}").status_code == code


# ======================================================================================= Open in Odoo links
def test_receipt_links_use_only_the_record_id_and_the_configured_base():
    assert build_receipt_url("https://odoo.example.test", 7) == "https://odoo.example.test/web#id=7&model=stock.picking&view_type=form"
    assert build_receipt_url("https://odoo.example.test/", 7).count("//") == 1
    for bad in (None, "", "javascript:alert(1)", "https://u:p@odoo.example.test", "ftp://x"):
        assert build_receipt_url(bad, 7) is None
    for bad_id in (None, 0, -1, True, "7", 2_147_483_648, 1.5):
        assert build_receipt_url("https://odoo.example.test", bad_id) is None


def test_the_link_is_missing_not_invented_when_no_base_is_configured(fast_hasher):
    e = PurchaseEnv(rows=ROWS, web_base=None)
    try:
        seed(e.engine, e.clock)
        body = e.get("/purchases/receipts/101").json()
        assert body["receipt"]["record_url"] is None and body["link"]["configured"] is False and "DASHBOARD_ODOO_WEB_URL" in body["link"]["message"]
        assert all(i["record_url"] is None for i in e.get("/purchases/receipts").json()["items"])
    finally:
        e.engine.dispose()


def test_a_url_like_value_in_the_data_never_becomes_a_link(env):
    seed(env.engine, env.clock, [pick(120, "https://evil.example/x", "assigned", 9, origin="http://evil.example/y")], [], replace=False)
    item = [i for i in env.get("/purchases/receipts", page_size=100).json()["items"] if i["id"] == 120][0]
    assert item["record_url"] == f"{WEB_BASE}/web#id=120&model=stock.picking&view_type=form"


# ======================================================================================= authorization and read-only behaviour
PATHS = ["/purchases/receipts", "/purchases/receipts/summary", "/purchases/receipts/options", "/purchases/receipts/101"]


@pytest.mark.parametrize("who", DENIED_USERS)
@pytest.mark.parametrize("path", PATHS)
def test_other_departments_get_403_and_no_data(env, who, path):
    r = env.get(path, who)
    assert r.status_code == 403 and r.json() == {"detail": "Forbidden"}


@pytest.mark.parametrize("who", ALLOWED_USERS)
def test_administrator_management_and_purchase_users_can_read(env, who):
    assert env.get("/purchases/receipts", who).status_code == 200 and env.get("/purchases/receipts/101", who).status_code == 200


@pytest.mark.parametrize("path", PATHS)
def test_unauthenticated_requests_get_401(env, path):
    assert env.client.get(path).status_code == 401


def test_only_get_routes_exist_and_nothing_is_written(env):
    from app.api.purchase_receipts import router
    assert {(m, r.path) for r in router.routes for m in r.methods} == {("GET", "/receipts"), ("GET", "/receipts/summary"),
                                                                      ("GET", "/receipts/options"), ("GET", "/receipts/{receipt_id}"),
                                                                      ("GET", "/receipts/nem-delayed")}
    with Session(env.engine) as s:
        before = sorted((r.model, r.odoo_id, json.dumps(r.data, sort_keys=True)) for r in s.scalars(select(OdooRecord)))
    h = env.headers("mgr.one", __import__("tests.purchase_support", fromlist=["MGMT_PW"]).MGMT_PW)
    for method in ("post", "put", "patch", "delete"):
        for path in ("/purchases/receipts", "/purchases/receipts/101"):
            assert getattr(env.client, method)(path, headers=h).status_code in (404, 405)
    for path in PATHS:
        env.get(path)
    with Session(env.engine) as s:
        assert before == sorted((r.model, r.odoo_id, json.dumps(r.data, sort_keys=True)) for r in s.scalars(select(OdooRecord)))


def test_only_approved_receipt_keys_come_back_and_extra_cached_values_never_do(env):
    seed(env.engine, env.clock, [pick(121, "WH/IN/00121", "assigned", 8, notes="SECRET-NOTE", message_ids=[1], access_token="TOKEN-XYZ")],
         [], replace=False)
    text = env.get("/purchases/receipts", page_size=100).text + env.get("/purchases/receipts/121").text
    assert "SECRET-NOTE" not in text and "TOKEN-XYZ" not in text
    assert set(env.get("/purchases/receipts/121").json()["receipt"]) == RECEIPT_KEYS
    assert set(env.get("/purchases/receipts").json()["items"][0]) == RECEIPT_KEYS


def test_the_cache_follows_a_new_sync_and_never_leaks_between_scopes(env):
    assert env.get("/purchases/receipts/summary").json()["total"] == 6
    seed(env.engine, env.clock, [pick(122, "WH/IN/00122", "assigned", 12, A, ANNA)], [], replace=False)
    assert env.get("/purchases/receipts/summary").json()["total"] == 7           # fingerprint changed: reloaded at once
    assert env.get("/purchases/receipts/summary").json()["meta"]["cache_state"] == "hit"
    assert env.get("/purchases/receipts", "quality.user").status_code == 403


def test_scope_helpers_fail_closed_without_purchase():
    for dept in (Department.QUALITY, Department.PROJECT, Department.HELPDESK, Department.MAINTENANCE):
        scope = DepartmentScope.for_user(Role.DEPARTMENT_USER, dept)
        assert "stock.picking" not in scope.odoo_models()
        from sqlalchemy import create_engine
        assert "false" in str(scoped_receipt_records(scope)).lower() or "0 = 1" in str(scoped_receipt_records(scope))
    admin = DepartmentScope.for_user(Role.ADMINISTRATOR, None)
    assert len(admin.odoo_models()) == 5 and "stock.move" not in str(scoped_odoo_records(admin).compile().params.values())
    assert "stock.picking" in str(scoped_receipt_records(admin).compile().params.values())


# ======================================================================================= provider and sync (fake Odoo)
FIELD_META = {
    "stock.picking": {"id": ("integer", None), "name": ("char", None), "state": ("selection", None), "delayed_count": ("integer", None),
                      "scheduled_date": ("datetime", None), "date_done": ("datetime", None), "create_date": ("datetime", None),
                      "origin": ("char", None), "picking_type_id": ("many2one", "stock.picking.type"), "picking_type_code": ("selection", None),
                      "partner_id": ("many2one", "res.partner"), "location_dest_id": ("many2one", "stock.location"),
                      "user_id": ("many2one", "res.users"), "purchase_id": ("many2one", "purchase.order"), "write_date": ("datetime", None)},
    "stock.move": {"id": ("integer", None), "picking_id": ("many2one", "stock.picking"), "product_id": ("many2one", "product.product"),
                   "product_uom": ("many2one", "uom.uom"), "product_uom_qty": ("float", None), "quantity": ("float", None),
                   "purchase_line_id": ("many2one", "purchase.order.line"), "write_date": ("datetime", None)}}


class FakeOdoo:
    """Records every request. Serves fields_get and keyset search_read from invented rows."""
    def __init__(self, data=None, meta=None):
        self.calls, self.data, self.meta = [], data or {"stock.picking": PICKINGS, "stock.move": MOVES}, meta or FIELD_META

    def call(self, model, method, args, kwargs):
        self.calls.append((model, method, args, kwargs))
        if method == "fields_get":
            return {n: {"type": t, "string": n, "relation": rel or False, "store": True} for n, (t, rel) in self.meta[model].items()}
        domain = args[0]
        rows = [r for r in self.data[model]]
        for term in domain:
            if isinstance(term, list) and term[:2] == ["id", ">"]:
                rows = [r for r in rows if r["id"] > term[2]]
        rows = sorted(rows, key=lambda r: r["id"])[:kwargs["limit"]]
        return [{k: v for k, v in r.items() if k in kwargs["fields"]} for r in rows]


def provider(fake=None):
    fake = fake or FakeOdoo()
    return fake, OdooReadOnlyProvider(fake)


def test_the_provider_adds_the_incoming_only_filter_and_only_approved_fields():
    fake, p = provider()
    p.fetch_page("stock.picking", af.RECEIPT_APPROVED_FIELDS["stock.picking"], limit=50)
    p.fetch_page("stock.move", af.RECEIPT_APPROVED_FIELDS["stock.move"], after_id=10, limit=50)
    assert fake.calls[0][2] == [[["picking_type_code", "=", "incoming"]]]
    assert fake.calls[1][2] == [[["picking_id.picking_type_code", "=", "incoming"], ["id", ">", 10]]]
    assert fake.calls[0][3]["order"] == "id asc" and fake.calls[0][3]["limit"] == 51
    inc = p.fetch_page("stock.picking", af.RECEIPT_APPROVED_FIELDS["stock.picking"], incremental=True,
                       after_write_date="2026-12-01 00:00:00", after_id=5, limit=10)
    assert fake.calls[2][2][0][0] == ["picking_type_code", "=", "incoming"] and fake.calls[2][2][0][1] == "|" and inc.records is not None


@pytest.mark.parametrize("model, fields", [("stock.picking", ["id", "message_ids"]), ("stock.picking", ["id", "move_ids"]),
                                           ("stock.picking", ["note"]), ("stock.move", ["id", "state"]), ("stock.move", ["price_unit"]),
                                           ("stock.move.line", ["id"]), ("res.partner", ["id"]), ("stock.picking.type", ["id"])])
def test_unapproved_fields_and_models_are_refused_before_any_request(model, fields):
    fake, p = provider()
    with pytest.raises(ProviderError):
        p.fetch_page(model, tuple(fields), limit=10)
    assert fake.calls == []


@pytest.mark.parametrize("domain", [[], [["picking_type_code", "=", "outgoing"]], [["picking_type_code", "in", ["incoming", "internal"]]],
                                    [["id", ">", 3]], [["picking_type_code", "=", "incoming"], ["state", "=", "done"]],
                                    [["picking_type_code", "=", "incoming"], ["delayed_count", ">", 5]],
                                    [["picking_type_code", "=", "incoming"], "|", ["id", ">", 1], ["id", "<", 9]]])
def test_the_receipt_filter_cannot_be_changed_or_extended_by_a_caller(domain):
    fake, p = provider()
    with pytest.raises(ProviderError) as e:
        p._call("stock.picking", "search_read", [domain], {"fields": ["id", "name"], "limit": 11, "order": "id asc"})
    assert e.value.code == "bad_request" and fake.calls == []


def test_write_and_other_methods_are_refused_for_receipts():
    fake, p = provider()
    for method in ("create", "write", "unlink", "read", "search", "button_validate", "action_confirm", "search_count", "call_kw"):
        with pytest.raises(ProviderError) as e:
            p._call("stock.picking", method, [[1]], {})
        assert e.value.code == "method_not_allowed"
    assert fake.calls == []


def test_a_wrong_relation_or_type_in_odoo_stops_the_sync_before_any_row_is_stored(env):
    meta = json.loads(json.dumps(FIELD_META))
    meta["stock.picking"]["purchase_id"] = ["many2one", "sale.order"]
    meta = {m: {k: tuple(v) for k, v in f.items()} for m, f in meta.items()}
    fake = FakeOdoo(meta=meta)
    sf = sessionmaker(env.engine)
    with Session(env.engine) as s:
        for r in s.scalars(select(OdooRecord).where(OdooRecord.model.in_(["stock.picking", "stock.move"]))):
            s.delete(r)
        s.commit()
    result = SyncService(sf, OdooReadOnlyProvider(fake)).sync_model("stock.picking", force_full=True)
    assert result.status == "failed" and result.error_code == "forbidden_field"
    assert [c[1] for c in fake.calls] == ["fields_get"]
    with Session(env.engine) as s:
        assert s.scalars(select(OdooRecord).where(OdooRecord.model == "stock.picking")).first() is None


def test_end_to_end_sync_then_the_api_shows_the_receipts(env):
    with Session(env.engine) as s:
        for r in s.scalars(select(OdooRecord).where(OdooRecord.model.in_(["stock.picking", "stock.move"]))):
            s.delete(r)
        s.commit()
    server = [p for p in PICKINGS if p["picking_type_code"] == "incoming"]          # what Odoo itself would return for the filter
    moves = [m for m in MOVES if m["picking_id"] and m["picking_id"][0] in {p["id"] for p in server}]
    fake = FakeOdoo({"stock.picking": server, "stock.move": moves})
    svc = SyncService(sessionmaker(env.engine), OdooReadOnlyProvider(fake), page_size=4)
    r1, r2 = svc.sync_model("stock.picking", force_full=True), svc.sync_model("stock.move", force_full=True)
    assert (r1.status, r2.status) == ("success", "success") and r1.pages_fetched > 1                # several pages, no duplicates
    assert r1.records_inserted == len(server) and r2.records_inserted == len(moves)
    methods = {(c[0], c[1]) for c in fake.calls}
    assert methods == {("stock.picking", "fields_get"), ("stock.picking", "search_read"), ("stock.move", "fields_get"), ("stock.move", "search_read")}
    assert ids(env.get("/purchases/receipts", page_size=100)) == [107, 106, 105, 104, 103, 101]
    assert {p["id"] for p in env.get("/purchases/receipts/101").json()["products"]} == {1, 2, 3}
    again = svc.sync_model("stock.picking", force_full=True)                                       # running again never duplicates
    assert again.records_inserted == 0 and again.records_updated == len(server)
    with Session(env.engine) as s:
        assert len(s.scalars(select(OdooRecord).where(OdooRecord.model == "stock.picking")).all()) == len(server)


def test_a_record_changed_in_odoo_is_updated_in_the_cache_and_its_old_values_disappear(env):
    seed(env.engine, env.clock, [pick(101, "WH/IN/00101", "done", 4, A, ANNA, [4, "P004"], "2026-12-10 20:00:00")], [], replace=False) if False else None
    with Session(env.engine) as s:
        row = s.scalars(select(OdooRecord).where(OdooRecord.model == "stock.picking", OdooRecord.odoo_id == 101)).one()
        row.data = {**row.data, "delayed_count": 3}              # Odoo later reports a lower count
        s.commit()
    assert 101 not in ids(env.get("/purchases/receipts", page_size=100))
    assert env.get("/purchases/receipts/101").status_code == 404


def test_existing_department_models_and_their_approved_fields_are_unchanged():
    assert af.ALLOWED_MODELS == ("purchase.order", "project.task", "maintenance.request", "quality.alert", "helpdesk.ticket")
    assert af.APPROVED_FIELDS["purchase.order"] == af.PURCHASE_ORDER_APPROVED_FIELDS and set(af.APPROVED_FIELDS) == set(af.ALLOWED_MODELS)
    assert af.RECEIPT_MODELS == ("stock.picking", "stock.move") and af.SYNC_MODELS == af.ALLOWED_MODELS + af.RECEIPT_MODELS
    assert af.RECEIPT_APPROVED_FIELDS["stock.picking"] == ("id", "name", "state", "delayed_count", "scheduled_date", "date_done", "create_date",
                                                           "origin", "picking_type_id", "picking_type_code", "partner_id", "location_dest_id",
                                                           "user_id", "purchase_id", "write_date")
    assert af.RECEIPT_APPROVED_FIELDS["stock.move"] == ("id", "picking_id", "product_id", "product_uom", "product_uom_qty", "quantity", "purchase_line_id")
    for banned in ("message_ids", "message_follower_ids", "activity_ids", "note", "move_line_ids", "move_ids", "attachment_ids", "price_unit"):
        assert not any(banned in f for f in af.RECEIPT_APPROVED_FIELDS.values())
    assert af.RECEIPT_DOMAIN_FILTERS == {"stock.picking": [["picking_type_code", "=", "incoming"]],
                                         "stock.move": [["picking_id.picking_type_code", "=", "incoming"]]}


def test_the_http_exception_was_not_carried_into_the_application():
    for folder in ("app", "desktop"):
        for f in (ROOT / folder).rglob("*.py"):
            text = f.read_text()
            assert "allow_insecure_http" not in text and "discover_receipt_metadata" not in text, f


def test_a_bad_relational_value_names_the_field_but_never_the_value():
    row = {"id": 1, "partner_id": [7, "x" * 600]}                    # display name over the limit
    with pytest.raises(ProviderError) as caught:
        af_row = __import__("app.sync.odoo_provider", fromlist=["restrict_relations"]).restrict_relations("stock.picking", row)
    assert "partner_id" in caught.value.message and "xxx" not in caught.value.message and "7" not in caught.value.message.split("'")[0]


@pytest.mark.parametrize("value, shape", [([7, 8], "list of 2: whole number, whole number"), ([7, "ab", 3], "list of 3: whole number, text of 2 characters, whole number"),
                                          (5, "a whole number"), ("secret-name", "a text of 11 characters"), ([0, "ab"], "whole number that is not positive")])
def test_the_error_describes_the_shape_of_a_bad_relation_but_not_its_content(value, shape):
    from app.sync.odoo_provider import restrict_relations
    with pytest.raises(ProviderError) as caught:
        restrict_relations("stock.picking", {"id": 1, "purchase_id": value})
    assert shape in caught.value.message and "secret" not in caught.value.message and "'ab'" not in caught.value.message


def test_only_the_receipt_purchase_link_may_have_a_long_name_and_nothing_is_trimmed():
    from app.sync.odoo_provider import restrict_relations
    long_name = "P" * 1036
    assert restrict_relations("stock.picking", {"id": 1, "purchase_id": [7, long_name]})["purchase_id"] == [7, long_name]
    with pytest.raises(ProviderError):
        restrict_relations("stock.picking", {"id": 1, "purchase_id": [7, "P" * 2049]})
    with pytest.raises(ProviderError):
        restrict_relations("stock.picking", {"id": 1, "partner_id": [7, "P" * 513]})          # every other field keeps the 512 limit
    assert af.FIELD_NAME_LENGTH_LIMITS == {("stock.picking", "purchase_id"): 2048, ("stock.move", "purchase_line_id"): 2048,
                                           ("stock.move", "product_id"): 2048}
    assert restrict_relations("stock.move", {"id": 1, "purchase_line_id": [7, "L" * 531]})["purchase_line_id"][1] == "L" * 531
    with pytest.raises(ProviderError):
        restrict_relations("stock.move", {"id": 1, "product_uom": [7, "L" * 513]})


# ======================================================================================= open receipts by default, closed on request
OPEN_IDS = {101, 103, 104, 106}                    # assigned, confirmed, confirmed, assigned (state of each is in PICKINGS)


def default_ids(env, **params):
    r = env.get_default("/purchases/receipts", page_size=100, **params)
    assert r.status_code == 200, r.text
    return {i["id"] for i in r.json()["items"]}


def test_the_default_view_lists_open_receipts_only_and_never_done_or_cancelled(env):
    assert default_ids(env) == OPEN_IDS
    assert not default_ids(env) & {105, 107}
    items = env.get_default("/purchases/receipts", page_size=100).json()["items"]
    assert {i["state_group"] for i in items} == {"open"} and all(i["is_open"] for i in items)


def test_the_open_states_are_ready_waiting_and_waiting_another_operation_but_not_draft():
    assert rc.OPEN_STATES == frozenset({"assigned", "confirmed", "waiting"})
    states = {s: rc.Receipt(1, "X", 9, s, None, None, None, None, None, None, None, None, None) for s in rc.STATE_LABELS}
    assert {s: r.group for s, r in states.items()} == {"draft": "draft", "waiting": "open", "confirmed": "open", "assigned": "open",
                                                       "done": "completed", "cancel": "cancelled"}
    assert rc.Receipt(1, "X", 9, "weird", None, None, None, None, None, None, None, None, None).group == "other"


def test_show_closed_receipts_adds_completed_and_cancelled_ones(env):
    assert default_ids(env, view="all") == OPEN_IDS | {105, 107}
    groups = {i["id"]: i["state_group"] for i in env.get_default("/purchases/receipts", view="all", page_size=100).json()["items"]}
    assert groups[105] == "completed" and groups[107] == "cancelled" and groups[101] == "open"


def test_the_state_filters_work_in_both_views(env):
    assert default_ids(env, state="assigned") == {101, 106}
    assert default_ids(env, state="confirmed") == {103, 104}
    assert default_ids(env, state="open") == OPEN_IDS
    assert default_ids(env, state="done") == {105}                      # an explicit state reaches closed receipts
    assert default_ids(env, state="cancel", view="all") == {107}
    assert default_ids(env, state="waiting") == set()
    assert default_ids(env, state="draft") == set()


def test_summary_cards_follow_the_selected_view_and_states(env):
    def card(**params):
        r = env.get_default("/purchases/receipts/summary", **params)
        assert r.status_code == 200, r.text
        return r.json()

    open_view = card()
    assert (open_view["view"], open_view["total"], open_view["delayed"], open_view["highly_delayed"], open_view["critically_delayed"]) == ("open", 4, 2, 1, 1)
    everything = card(view="all")
    assert (everything["total"], everything["delayed"], everything["highly_delayed"], everything["critically_delayed"]) == (6, 2, 2, 2)
    assert card(state="done")["total"] == 1 and card(state="done")["highly_delayed"] == 1
    assert card(state="cancel")["critically_delayed"] == 1
    assert card(state="assigned")["total"] == 2
    # the hint line counts every group whatever is selected
    assert open_view["all_groups"] == {"open": 4, "completed": 1, "cancelled": 1, "draft": 0, "other": 0}
    assert card(state="done")["all_groups"] == open_view["all_groups"]
    assert env.get_default("/purchases/receipts/summary", view="bogus").status_code == 422
    assert env.get_default("/purchases/receipts", view="bogus").status_code == 422


def test_each_receipt_is_still_counted_in_one_band_only_in_every_view(env):
    for params in ({}, {"view": "all"}, {"state": "done"}):
        c = env.get_default("/purchases/receipts/summary", **params).json()
        assert c["total"] == c["delayed"] + c["highly_delayed"] + c["critically_delayed"]
        assert c["more_than_10"] == c["highly_delayed"] + c["critically_delayed"] and c["more_than_15"] == c["critically_delayed"]


def test_pagination_and_totals_stay_consistent_with_the_view(env):
    first = env.get_default("/purchases/receipts", page_size=3).json()
    second = env.get_default("/purchases/receipts", page_size=3, page=2).json()
    assert first["total"] == second["total"] == 4 and first["pages"] == 2
    assert len(first["items"]) == 3 and len(second["items"]) == 1
    assert {i["id"] for i in first["items"]} | {i["id"] for i in second["items"]} == OPEN_IDS
    both = env.get_default("/purchases/receipts", page_size=4, view="all").json()
    assert both["total"] == 6 and both["pages"] == 2
    assert env.get_default("/purchases/receipts", view="all", min_delay=10, page_size=100).json()["total"] == 4


def test_filters_combine_with_the_open_default(env):
    assert default_ids(env, level="critically_delayed") == {106}                  # 107 is critical but Cancelled
    assert default_ids(env, level="critically_delayed", view="all") == {106, 107}
    assert default_ids(env, supplier_id=10) == {101, 103}


def test_the_default_still_excludes_internal_and_outgoing_receipts_and_keeps_the_thresholds(env):
    assert not default_ids(env, view="all") & {102, 108, 109, 110, 111, 112, 113}
    assert (rc.THRESHOLD_DELAYED, rc.THRESHOLD_HIGH, rc.THRESHOLD_CRITICAL) == (5, 10, 15)
    assert [rc.alert_level(n) for n in (5, 6, 10, 11, 15, 16)] == [None, "delayed", "delayed", "highly_delayed", "highly_delayed", "critically_delayed"]


# ----------------------------------------------------------------------- quantities by receipt state
def products(env, rid):
    return {p["id"]: p for p in env.get_default(f"/purchases/receipts/{rid}").json()["products"]}


def test_an_open_receipt_shows_the_demand_not_received_yet_and_the_whole_demand_remaining(env):
    for rid in (101, 104):
        for p in products(env, rid).values():
            assert p["received"] is None and p["received_status"] == "not_received_yet"
            assert p["remaining"] == p["ordered"] and p["remaining_is_calculated"] is True
    p = products(env, 101)
    assert (p[1]["ordered"], p[1]["remaining"], p[1]["unit"]["name"]) == ("10", "10", "Units")
    assert (p[2]["ordered"], p[2]["remaining"], p[2]["unit"]["name"]) == ("5", "5", "kg")            # Odoo's Quantity (8) is not shown


def test_a_done_receipt_shows_the_received_quantity_and_calculates_the_remainder(env):
    p = products(env, 105)
    assert (p[8]["ordered"], p[8]["received"], p[8]["remaining"], p[8]["received_status"]) == ("10", "4", "6", "received")
    assert (p[9]["ordered"], p[9]["received"], p[9]["remaining"]) == ("5", "8", "0")                  # never negative
    assert (p[10]["ordered"], p[10]["received"], p[10]["remaining"]) == ("12.5", "2.25", "10.25")
    assert p[9]["unit"]["name"] == "kg" and p[8]["unit"]["name"] == "Units"


def test_missing_quantities_are_handled_safely(env):
    p = products(env, 105)
    assert (p[11]["ordered"], p[11]["received"], p[11]["received_status"], p[11]["remaining"]) == ("3", None, "unknown", None)
    assert (p[12]["ordered"], p[12]["received"], p[12]["remaining"]) == (None, "2", None)
    assert products(env, 101)[3]["remaining"] == "2"                                                  # open: demand known
    no_demand = rc.Move(1, None, None, None, Decimal(1), None)
    assert no_demand.remaining("assigned") is None and no_demand.remaining("done") is None
    assert rc.Move(1, None, None, Decimal(3), None, None).remaining("assigned") == Decimal(3)


def test_a_cancelled_receipt_is_not_shown_as_received(env):
    detail = env.get_default("/purchases/receipts/107")
    assert detail.status_code == 200 and detail.json()["receipt"]["state_group"] == "cancelled"
