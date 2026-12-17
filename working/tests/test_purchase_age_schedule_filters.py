"""Stage 7C: ``GET /purchases`` filters ``age`` (whole days since the ORDER date) and ``schedule`` (confirmed open orders only).
Synthetic data (tests/test_purchase_intelligence.py); the test clock makes the business date 2026-12-14 (Asia/Kolkata).

Order dates (IST dates): P001 12-01 (13 days), P002 12-01, P003 11-01 (43), P004 08-01 (135), P005 12-01, P006/P007 01-01 (347),
P008 11-29 (15 days, 23:59:59 IST edge is 11-29 18:29:59 UTC = 11-29 23:59:59 IST), P009 11-30 (14), P010 12-06 (8), P011 12-07 (7),
P012 none, P013 12-01, P014 12-01."""
import pytest

from tests.auth_support import fast_hasher  # noqa: F401
from tests.purchase_support import PurchaseEnv
from tests.test_purchase_intelligence import ROWS


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv(rows=ROWS)
    yield e
    e.engine.dispose()


def ids(env, **params):
    r = env.get("/purchases", "mgr.one", page_size=100, sort="number", direction="asc", **params)
    assert r.status_code == 200, r.text
    return [i["id"] for i in r.json()["items"]]


def test_age_filters_use_whole_days_since_the_order_date(env):
    assert ids(env, age="within_3") == []                                                    # nothing was ordered in the last 3 days
    assert ids(env, age="over_3") == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 14]           # P012 has no order date: not aged
    assert ids(env, age="over_7") == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 13, 14]               # P011 is exactly 7 days: not over 7
    assert ids(env, age="over_15") == [3, 4, 6, 7]                                           # P008 is 15 days: not over 15


def test_an_order_without_an_order_date_is_never_aged(env):
    for age in ("within_3", "over_3", "over_7", "over_15"):
        assert 12 not in ids(env, age=age)


def test_age_is_separate_from_the_state_and_does_not_imply_a_delay(env):
    assert 6 in ids(env, age="over_15") and 7 in ids(env, age="over_15")                   # closed orders are listed too, unfiltered by state
    assert ids(env, age="over_15", group="open") == [3, 4]


def test_schedule_filters_apply_to_confirmed_open_orders_only(env):
    assert ids(env, schedule="passed") == [1, 3, 4, 13]                  # expected before 2026-12-14; P002 is today, P014 is in the future
    assert ids(env, schedule="on_time") == [2, 14]                       # today or later
    assert ids(env, schedule="approaching") == [2]                       # 0..3 days ahead; P014 is far away
    assert ids(env, schedule="none") == [5]                              # confirmed with no expected date; RFQs and approvals are excluded


def test_drafts_approvals_and_closed_orders_are_never_in_a_schedule_filter(env):
    every = set()
    for sch in ("on_time", "approaching", "passed", "none"):
        every |= set(ids(env, schedule=sch))
    assert every.isdisjoint({6, 7, 8, 9, 10, 11, 12})


def test_filters_combine_with_search_sort_and_paging(env):
    assert ids(env, schedule="passed", age="over_15") == [3, 4]
    r = env.get("/purchases", "mgr.one", schedule="passed", sort="expected_date", direction="asc", page=1, page_size=2).json()
    assert [i["id"] for i in r["items"]] == [4, 3] and r["total"] == 4 and r["pages"] == 2


@pytest.mark.parametrize("params", [{"age": "over_30"}, {"age": ""}, {"schedule": "late"}, {"schedule": "overdue"}, {"age": "1; drop"}])
def test_unknown_values_are_rejected(env, params):
    assert env.get("/purchases", "mgr.one", **params).status_code == 422


def test_other_departments_are_still_denied(env):
    assert env.get("/purchases", "project.user", age="over_3").status_code == 403
