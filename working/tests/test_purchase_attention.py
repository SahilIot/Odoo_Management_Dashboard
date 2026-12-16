"""Stage 7B.1c: approval / RFQ ageing (``/purchases/intelligence/attention``). Synthetic data only (no Odoo, no PostgreSQL).

Test clock: 2026-12-14 10:00 UTC = 15:30 IST, so the business "today" is 2026-12-14 (same data and clock as test_purchase_intelligence).
"""
import time
from datetime import date

import pytest

from app.purchases import attention as at
from app.purchases import intelligence as ix
from tests.auth_support import fast_hasher  # noqa: F401
from tests.purchase_support import PurchaseEnv
from tests.test_purchase_intelligence import BASE, O, ROWS, TODAY

PATH = BASE + "/attention"


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv(rows=ROWS)
    yield e
    e.engine.dispose()


def placed(days_ago, state="to approve", oid=1):
    from datetime import timedelta
    d = TODAY - timedelta(days=days_ago)
    return O(oid, state, placed=f"{d.isoformat()} 08:00:00")


def counts(group):
    return {b["bucket"]: b["count"] for b in group["ageing"]}


# ---- thresholds and buckets ---------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("age,over,bucket", [(0, False, "0-7 days"), (7, False, "0-7 days"), (8, True, "8-14 days"),
                                              (14, True, "8-14 days"), (15, True, "15-30 days"), (30, True, "15-30 days"),
                                              (31, True, "31-90 days"), (90, True, "31-90 days"), (91, True, "91-365 days"),
                                              (365, True, "91-365 days"), (366, True, "Over 365 days")])
def test_approval_threshold_boundary_is_strictly_more_than_seven_days(age, over, bucket):
    g = at.age_group([placed(age)], at.APPROVAL_STATES, 7, TODAY)
    assert g["total"] == 1 and g["over_threshold"] == int(over) and counts(g)[bucket] == 1 and sum(counts(g).values()) == 1


@pytest.mark.parametrize("age,over", [(14, False), (15, True)])
def test_rfq_threshold_boundary_is_strictly_more_than_fourteen_days(age, over):
    for state in ("draft", "sent"):
        g = at.age_group([placed(age, state)], at.RFQ_STATES, 14, TODAY)
        assert g["over_threshold"] == int(over) and g["threshold_days"] == 14


def test_every_bucket_is_wholly_over_or_wholly_within_its_threshold():
    for threshold in (7, 14):
        for label, low, high in at.BUCKETS:
            ages = range(low, (high if high is not None else low + 50) + 1)
            assert len({a > threshold for a in ages}) == 1, (threshold, label)
    g = at.attention([], TODAY)
    assert [b["over_threshold"] for b in g["approval"]["ageing"]] == [False, True, True, True, True, True]
    assert [b["over_threshold"] for b in g["rfq"]["ageing"]] == [False, False, True, True, True, True]


def test_buckets_are_contiguous_and_cover_every_age():
    assert at.BUCKETS[0][1] == 0 and at.BUCKETS[-1][2] is None
    for (_a, _l, high), (_b, low, _h) in zip(at.BUCKETS, at.BUCKETS[1:]):
        assert low == high + 1
    for age in range(0, 800):
        assert 0 <= at._bucket_index(age) < len(at.BUCKETS)


# ---- missing and future dates, other states ---------------------------------------------------------------------------------------------
def test_missing_order_dates_are_not_assessable_and_future_dates_are_separate():
    orders = [O(1, "to approve"), O(2, "to approve"), placed(3, oid=3), placed(-2, oid=4)]
    g = at.age_group(orders, at.APPROVAL_STATES, 7, TODAY)
    assert (g["total"], g["not_assessable"], g["future_dated"], g["over_threshold"]) == (4, 2, 1, 0)
    assert sum(counts(g).values()) == 1 and g["oldest_days"] == 3          # neither the missing nor the future-dated order is bucketed


def test_only_the_right_states_are_counted_and_an_empty_group_reports_no_oldest_age():
    orders = [placed(40, s, oid=i) for i, s in enumerate(("purchase", "done", "cancel", "draft", "sent", "to approve", "weird"), 1)]
    a, r = at.age_group(orders, at.APPROVAL_STATES, 7, TODAY), at.age_group(orders, at.RFQ_STATES, 14, TODAY)
    assert a["total"] == 1 and r["total"] == 2
    empty = at.age_group([], at.APPROVAL_STATES, 7, TODAY)
    assert empty["total"] == 0 and empty["oldest_days"] is None and sum(counts(empty).values()) == 0


def test_age_uses_the_kolkata_calendar_date_of_date_order():
    late_evening_utc = O(1, "to approve", placed="2026-12-06 18:30:00")        # 00:00 on 12-07 in Kolkata -> 7 days, not over
    just_before = O(2, "to approve", placed="2026-12-06 18:29:59")            # 23:59:59 on 12-06 in Kolkata -> 8 days, over
    g = at.age_group([late_evening_utc, just_before], at.APPROVAL_STATES, 7, TODAY)
    assert g["over_threshold"] == 1 and counts(g)["0-7 days"] == 1 and counts(g)["8-14 days"] == 1


# ---- the endpoint -------------------------------------------------------------------------------------------------------------------------------
def test_endpoint_matches_the_follow_up_rule_counts(env):
    b = env.get(PATH, "mgr.one").json()
    f = env.get(BASE + "/follow-up", "mgr.one").json()
    assert b["approval"]["over_threshold"] == f["rule_counts"]["approval_over_7_days"] == 1
    assert b["rfq"]["over_threshold"] == f["rule_counts"]["rfq_over_14_days"] == 1
    assert b["approval"]["not_assessable"] == f["not_assessable"]["approval_over_7_days"] == 1
    assert b["rfq"]["not_assessable"] == f["not_assessable"]["rfq_over_14_days"] == 0


def test_endpoint_content_labels_and_provenance(env):
    b = env.get(PATH, "mgr.one").json()
    assert (b["approval"]["total"], b["approval"]["oldest_days"], b["approval"]["threshold_days"]) == (3, 8, 7)
    assert counts(b["approval"])["0-7 days"] == 1 and counts(b["approval"])["8-14 days"] == 1
    assert (b["rfq"]["total"], b["rfq"]["oldest_days"], b["rfq"]["threshold_days"]) == (2, 15, 14)
    assert counts(b["rfq"])["8-14 days"] == 1 and counts(b["rfq"])["15-30 days"] == 1
    assert b["basis"] == "Estimated" and b["age_note"] == ix.AGE_ESTIMATE_NOTE and "date_order" in b["age_note"]
    assert b["provenance"]["ageing"] == "Estimated" and b["provenance"]["not_assessable"] == "Calculated"
    assert b["meta"]["business_today"] == TODAY.isoformat() and b["meta"]["from_cache"] is True
    assert env.get(PATH, "mgr.one").headers["cache-control"] == "no-store"


@pytest.mark.parametrize("who", ["mgr.one", "admin.one", "purchase.user"])
def test_purchase_capable_users_can_read(env, who):
    assert env.get(PATH, who).status_code == 200


@pytest.mark.parametrize("who", ["project.user", "maintenance.user", "quality.user", "helpdesk.user"])
def test_other_departments_are_denied_and_audited(env, who):
    before = len(env.audit("access_denied"))
    r = env.get(PATH, who)
    assert r.status_code == 403 and r.json() == {"detail": "Forbidden"}
    assert len(env.audit("access_denied")) == before + 1


def test_unauthenticated_requests_get_401_and_there_is_no_write_route(env):
    assert env.client.get(PATH).status_code == 401
    assert env.client.get(PATH, headers={"Authorization": "Bearer nonsense"}).status_code == 401
    for method in ("post", "put", "patch", "delete"):
        assert getattr(env.client, method)(PATH).status_code in (401, 403, 405)


def test_synthetic_benchmark_data_set_of_20000_orders_is_fast_and_consistent():
    orders = []
    for i in range(20_000):
        d = date.fromordinal(TODAY.toordinal() - (i % 500))
        orders.append(O(i + 1, ("to approve", "draft", "sent", "purchase", "done", "cancel")[i % 6], placed=f"{d.isoformat()} 08:00:00"))
    start = time.perf_counter()
    result = at.attention(orders, TODAY)
    elapsed = time.perf_counter() - start
    for key in ("approval", "rfq"):
        g = result[key]
        assert sum(b["count"] for b in g["ageing"]) + g["not_assessable"] + g["future_dated"] == g["total"]
    assert result["approval"]["total"] == 3334 and result["rfq"]["total"] == 6667
    assert elapsed < 2.0, elapsed             # generous ceiling; the real figure is a few milliseconds
