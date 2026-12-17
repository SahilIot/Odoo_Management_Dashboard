"""PO Receipt NEM - Delayed Orders: only PO Receipts NEM receipts with the ACTUAL Odoo Delay Count (delayed_count) 5 or more, with a
direct Odoo link per row. Offline: the real app on in-memory SQLite, invented data. Nothing here contacts Odoo."""
from pathlib import Path

import pytest

from app.purchases import nem_delays as nd
from tests.auth_support import MGMT_PW, fast_hasher  # noqa: F401
from tests.purchase_support import ROWS, WEB_BASE, PurchaseEnv
from tests.test_purchase_receipts import ALLOWED_USERS, DENIED_USERS, A, ANNA, B, BEN, pick, seed

ROOT = Path(__file__).resolve().parents[1]
NEM, NEI, RET = [1, "NEW ERA MACHINES PRIVATE LIMITED: PO Receipts NEM"], [2, "NEW ERA INDUSTRIES: PO Receipts NEI"], [3, "NEW ERA MACHINES PRIVATE LIMITED: Returnable Incoming at Input NEM"]
PATH = "/purchases/receipts/nem-delayed"

PICKINGS = [
    pick(1, "N/4", "assigned", 4, A, ANNA, False, "2026-12-10 10:00:00", ptype=NEM),                 # 4: excluded
    pick(2, "N/5", "assigned", 5, A, ANNA, [4, "P004"], "2026-12-10 20:00:00", ptype=NEM),            # 5: included
    pick(3, "N/6", "assigned", 6, B, BEN, [3, "P003"], "2026-12-11 08:00:00", ptype=NEM),
    pick(4, "N/10", "assigned", 10, B, BEN, False, "2026-12-12 08:00:00", ptype=NEM),
    pick(5, "N/15", "assigned", 15, A, ANNA, False, False, ptype=NEM),
    pick(6, "I/9", "assigned", 9, A, ANNA, False, "2026-12-10 10:00:00", ptype=NEI),                  # another operation type
    pick(7, "R/9", "assigned", 9, A, ANNA, False, "2026-12-10 10:00:00", ptype=RET),                  # another operation type
    pick(8, "N/INT", "assigned", 9, A, ANNA, False, "2026-12-10 10:00:00", code="internal", ptype=NEM),   # not incoming
    pick(9, "N/OUT", "assigned", 9, A, ANNA, False, "2026-12-10 10:00:00", code="outgoing", ptype=NEM),
    pick(10, "N/X", "assigned", 9, A, ANNA, False, "2026-12-10 10:00:00", ptype=[4, "NEW ERA MACHINES PRIVATE LIMITED: XPO Receipts NEM"]),
    pick(11, "N/BAD", "assigned", "9", A, ANNA, False, "2026-12-10 10:00:00", ptype=NEM),             # text, not a whole number
    pick(13, "N/DONE", "done", 10, B, BEN, False, "2026-12-12 08:00:00", ptype=NEM, date_done="2026-12-13 08:00:00"),   # not Ready: excluded
    pick(14, "N/CANC", "cancel", 15, A, ANNA, False, False, ptype=NEM),
    pick(15, "N/WAIT", "waiting", 9, A, ANNA, False, "2026-12-10 10:00:00", ptype=NEM),
    pick(16, "N/DRAFT", "draft", 9, A, ANNA, False, "2026-12-10 10:00:00", ptype=NEM),
    pick(17, "N/CONF", "confirmed", 9, A, ANNA, False, "2026-12-10 10:00:00", ptype=NEM),
    pick(18, "N/NOSTATE", False, 9, A, ANNA, False, "2026-12-10 10:00:00", ptype=NEM),
    pick(19, "N/R4", "assigned", 4, A, ANNA, False, "2026-12-10 10:00:00", ptype=NEM),                # Ready but below 5: excluded
    pick(12, "N/NONE", "assigned", 9, A, ANNA, False, "2026-12-10 10:00:00", ptype=False),
]


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv(rows=ROWS)
    seed(e.engine, e.clock, pickings=PICKINGS, moves=[])
    yield e
    e.engine.dispose()


def listing(env, **params):
    r = env.get(PATH, **params)
    assert r.status_code == 200, r.text
    return r.json()


def test_delay_count_four_is_excluded_and_five_six_ten_are_included(env):
    ids = [i["id"] for i in listing(env, page_size=100)["items"]]
    assert 1 not in ids                                  # 4
    assert {2, 3, 4, 5} <= set(ids)                      # 5, 6, 10, 15
    counts = {i["id"]: i["delay_count"] for i in listing(env, page_size=100)["items"]}
    assert counts == {2: 5, 3: 6, 4: 10, 5: 15}


def test_only_the_po_receipts_nem_operation_type_is_listed(env):
    body = listing(env, page_size=100)
    assert sorted(i["id"] for i in body["items"]) == [2, 3, 4, 5] and body["total"] == 4
    for other in (6, 7, 8, 9, 10, 11, 12):               # NEI, Returnable, internal, outgoing, similar name, text count, no type
        assert other not in [i["id"] for i in body["items"]], other


def test_only_ready_receipts_are_listed_other_states_are_excluded_in_the_backend(env):
    body = listing(env, page_size=100)
    assert {i["state"] for i in body["items"]} == {"assigned"} and {i["state_label"] for i in body["items"]} == {"Ready"}
    ids = {i["id"] for i in body["items"]}
    assert ids == {2, 3, 4, 5} and body["total"] == 4                                  # total counts Ready receipts only
    assert 19 not in ids and 1 not in ids                                              # Ready with a delay count of 4: below the threshold
    for excluded, why in ((13, "done"), (14, "cancel"), (15, "waiting"), (16, "draft"), (17, "confirmed"), (18, "no state")):
        assert excluded not in ids, why                                                # delay count 9-15 but not Ready
    assert listing(env, page_size=2)["total"] == 4                                      # the total is the filtered count at any page size


def test_the_state_rule_uses_the_stored_state_only():
    assert nd.REQUIRED_STATE == "assigned" and nd.MIN_DELAY_COUNT == 5


def test_the_type_name_must_match_exactly():
    assert nd.is_nem_type((1, "NEW ERA MACHINES PRIVATE LIMITED: PO Receipts NEM"))
    assert nd.is_nem_type((1, "PO Receipts NEM"))
    for name in ("NEW ERA INDUSTRIES: PO Receipts NEI", "X: XPO Receipts NEM", "PO Receipts NEM Extra", "", "PO Receipts NEMX"):
        assert not nd.is_nem_type((1, name)), name
    assert not nd.is_nem_type(None)
    assert nd.MIN_DELAY_COUNT == 5


def test_no_bands_cards_or_calculation_only_the_stored_count_highest_first(env):
    body = listing(env)
    assert [i["delay_count"] for i in body["items"]] == [15, 10, 6, 5]
    assert set(body) == {"title", "min_delay_count", "items", "total", "page", "page_size", "pages", "as_of", "truncated", "link"}
    assert body["title"] == "PO Receipt NEM - Delayed Orders" and body["min_delay_count"] == 5
    assert set(body["items"][0]) == {"id", "number", "supplier", "delay_count", "state", "state_label", "scheduled_date", "purchase_order",
                                     "responsible", "record_url"}


def test_every_row_has_the_direct_odoo_link_built_from_its_record_id(env):
    for item in listing(env, page_size=100)["items"]:
        assert item["record_url"] == f"{WEB_BASE}/web#id={item['id']}&model=stock.picking&view_type=form"


def test_the_row_values(env):
    row = next(i for i in listing(env, page_size=100)["items"] if i["id"] == 2)
    assert (row["number"], row["state"], row["state_label"]) == ("N/5", "assigned", "Ready")
    assert row["supplier"] == {"id": 10, "name": "Alpha Ltd"} and row["responsible"] == {"id": 5, "name": "Buyer Anna"}
    assert row["purchase_order"] == {"id": 4, "name": "P004"} and row["scheduled_date"] == "2026-12-10T20:00:00Z"
    bare = next(i for i in listing(env, page_size=100)["items"] if i["id"] == 5)
    assert bare["scheduled_date"] is None and bare["purchase_order"] is None and bare["state_label"] == "Ready"


def test_pagination(env):
    first, second = listing(env, page_size=3), listing(env, page_size=3, page=2)
    assert first["total"] == second["total"] == 4 and first["pages"] == 2
    assert [i["id"] for i in first["items"]] == [5, 4, 3] and [i["id"] for i in second["items"]] == [2]
    assert listing(env, page_size=3, page=5)["items"] == []
    for bad in ({"page": 0}, {"page_size": 0}, {"page_size": 101}):
        assert env.get(PATH, **bad).status_code == 422


@pytest.mark.parametrize("who", ALLOWED_USERS)
def test_purchase_users_can_read(env, who):
    assert env.get(PATH, who=who).status_code == 200


@pytest.mark.parametrize("who", DENIED_USERS)
def test_other_departments_are_refused(env, who):
    assert env.get(PATH, who=who).status_code == 403


def test_it_needs_a_login(env):
    assert env.client.get(PATH).status_code == 401


def test_the_list_follows_a_new_sync_and_is_read_only(env):
    assert listing(env)["total"] == 4
    seed(env.engine, env.clock, pickings=[pick(20, "N/20", "assigned", 7, A, ANNA, False, "2026-12-14 10:00:00", ptype=NEM)], moves=[],
         replace=False)
    assert listing(env)["total"] == 5 and listing(env)["items"][2]["number"] == "N/20"        # the cache follows a new sync at once
    for verb in ("post", "put", "patch", "delete"):
        assert getattr(env.client, verb)(PATH, headers=env.headers("mgr.one", MGMT_PW)).status_code == 405
    src = (ROOT / "app/purchases/nem_delays.py").read_text() + (ROOT / "app/api/purchase_receipts.py").read_text()
    for banned in ("xmlrpc", "write(", "unlink", "create(", "requests.", "httpx"):
        assert banned not in src, banned


def test_every_item_carries_its_odoo_record_id_and_without_a_configured_base_the_link_is_absent_not_invented(fast_hasher):
    e = PurchaseEnv(web_base=None, rows=ROWS)
    seed(e.engine, e.clock, pickings=PICKINGS, moves=[])
    body = e.get(PATH, page_size=100).json()
    assert [i["id"] for i in body["items"]] == [5, 4, 3, 2] and all(type(i["id"]) is int for i in body["items"])
    assert all(i["record_url"] is None for i in body["items"]) and body["link"]["configured"] is False
    e.engine.dispose()
