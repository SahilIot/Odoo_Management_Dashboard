"""Stage 7B.3: ``GET /purchases/intelligence/follow-up/people`` (which buyers have orders needing follow-up). Synthetic data only."""
import pytest

from tests.auth_support import fast_hasher  # noqa: F401
from tests.purchase_support import PurchaseEnv
from tests.test_purchase_intelligence import ROWS, TODAY, ok, row  # noqa: F401  (same synthetic orders as the follow-up list)

PATH = "/follow-up/people"


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv(rows=ROWS)
    yield e
    e.engine.dispose()


def test_one_row_per_buyer_with_counts_taken_from_the_follow_up_rules(env):
    b = ok(env, PATH)
    assert b["total"] == 3 and b["orders_needing_follow_up"] == 8 and b["pages"] == 1
    names = [i["buyer"]["name"] if i["buyer"] else None for i in b["items"]]
    assert names == ["Buyer Anna", "Buyer Ben", None]                     # most orders first, the no-buyer row last
    anna, ben, nobody = b["items"]
    assert anna["orders"] == 3 and anna["rule_counts"] == {"expected_date_passed": 1, "approval_over_7_days": 0, "rfq_over_14_days": 1,
                                                         "missing_buyer": 0, "missing_expected_date": 1}
    assert anna["oldest_days"] == 15 and anna["suppliers"] == 1           # P008 RFQ, about 15 days; P001 and P008 are Alpha, P005 has none
    assert ben["orders"] == 2 and ben["oldest_days"] == 30 and ben["suppliers"] == 1
    assert nobody["buyer"] is None and nobody["orders"] == 3 and nobody["oldest_days"] == 104
    assert nobody["buyer_note"] == "No responsible buyer assigned in Odoo." and anna["buyer_note"] is None
    assert nobody["rule_counts"]["missing_buyer"] == 3


def test_the_totals_agree_with_the_follow_up_list(env):
    people = ok(env, PATH)
    listing = ok(env, "/follow-up")
    assert people["orders_needing_follow_up"] == listing["total"]
    for item in people["items"]:
        params = {"unassigned": "true"} if item["buyer"] is None else {"user_id": item["buyer"]["id"]}
        assert ok(env, "/follow-up", **params)["total"] == item["orders"]


def test_only_names_and_counts_are_returned_and_contact_details_are_unavailable(env):
    b = ok(env, PATH)
    assert b["provenance"]["contact_details"] == "Unavailable"
    for item in b["items"]:
        assert set(item) == {"buyer", "buyer_note", "orders", "rule_counts", "oldest_days", "suppliers", "contact_details"}
        assert item["contact_details"] == "Unavailable" and set(item["buyer"] or {"id": 0, "name": ""}) == {"id", "name"}
    assert b["thresholds"] == {"approval_days": 7, "rfq_days": 14} and "order date" in b["age_note"]
    assert b["meta"]["from_cache"] is True and b["meta"]["business_today"] == "2026-12-14"


def test_pagination(env):
    p = ok(env, PATH, page=2, page_size=2)
    assert p["total"] == 3 and p["pages"] == 2 and [i["buyer"] for i in p["items"]] == [None]


@pytest.mark.parametrize("params", [{"page": 0}, {"page_size": 0}, {"page_size": 1000}, {"page": "x"}])
def test_bad_parameters_are_rejected(env, params):
    assert env.get("/purchases/intelligence" + PATH, "mgr.one", **params).status_code == 422


def test_an_empty_cache_gives_an_empty_but_valid_answer(fast_hasher):
    e = PurchaseEnv(rows=[])
    try:
        b = ok(e, PATH)
        assert b["items"] == [] and b["total"] == 0 and b["pages"] == 0 and b["orders_needing_follow_up"] == 0
    finally:
        e.engine.dispose()


def test_only_get_is_allowed(env):
    for method in ("post", "put", "patch", "delete"):
        r = env.client.request(method.upper(), "/purchases/intelligence" + PATH)
        assert r.status_code in (401, 405), (method, r.status_code)


@pytest.mark.parametrize("who", ["mgr.one", "admin.one", "purchase.user"])
def test_purchase_capable_users_can_read(env, who):
    assert env.get("/purchases/intelligence" + PATH, who).status_code == 200


@pytest.mark.parametrize("who", ["project.user", "maintenance.user", "quality.user", "helpdesk.user"])
def test_other_departments_are_denied_and_audited(env, who):
    before = len(env.audit("access_denied"))
    r = env.get("/purchases/intelligence" + PATH, who)
    assert r.status_code == 403 and r.json() == {"detail": "Forbidden"}
    assert len(env.audit("access_denied")) == before + 1


def test_an_unauthenticated_request_is_refused(env):
    assert env.client.get("/purchases/intelligence" + PATH).status_code == 401
