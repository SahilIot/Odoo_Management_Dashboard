"""Stage 6A: Purchase Intelligence calculations and endpoints. Synthetic data only (no Odoo, no PostgreSQL).

The test clock is 2026-12-14 10:00 UTC = 15:30 on 2026-12-14 in Asia/Kolkata, so the business "today" is 2026-12-14.
"""
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.models.auth import AuditLog
from app.models.sync import SyncRun
from app.purchases import intelligence as ix
from app.purchases import rules
from app.purchases.service import Order
from tests.auth_support import MGMT_PW, T0, fast_hasher  # noqa: F401
from tests.purchase_support import PurchaseEnv, SECRET_MARKERS

BASE = "/purchases/intelligence"
TODAY = date(2026, 12, 14)
ANNA, BEN = [5, "Buyer Anna"], [6, "Buyer Ben"]
A, B = [10, "Alpha Ltd"], [11, "Beta GmbH"]
USD, EUR = [2, "USD"], [1, "EUR"]


def _dt(text):
    return rules.parse_odoo_datetime(text)


def O(oid, state="purchase", planned=None, placed=None, supplier=None, buyer=None, amount=None, currency=None, write=None):
    return Order(id=oid, number=f"P{oid:03d}", supplier=tuple(supplier) if supplier else None, date_order=_dt(placed),
                 date_planned=_dt(planned), responsible=tuple(buyer) if buyer else None, state=state,
                 amount=Decimal(str(amount)) if amount is not None else None, currency=tuple(currency) if currency else None,
                 write_date=_dt(write))


def row(oid, state, planned=None, placed=None, supplier=False, user=False, amount=None, currency=False, write="2026-12-14 09:00:00", **extra):
    d = {"id": oid, "name": f"P{oid:03d}", "partner_id": supplier, "date_order": placed or False, "date_planned": planned or False,
         "user_id": user, "state": state, "amount_total": amount, "currency_id": currency, "write_date": write}
    d.update(extra)
    return d


ROWS = [
    row(1, "purchase", "2026-12-13 18:29:59", "2026-12-01 08:00:00", A, ANNA, 100.0, USD),          # 23:59:59 IST on the 13th: 1 day
    row(2, "purchase", "2026-12-13 18:30:00", "2026-12-01 08:00:00", B, BEN, 200.0, EUR),           # 00:00 IST on the 14th: today
    row(3, "purchase", "2026-11-14 08:00:00", "2026-11-01 08:00:00", B, BEN, 300.0, EUR),           # 30 days
    row(4, "purchase", "2026-09-01 08:00:00", "2026-08-01 08:00:00", A, False, 50.5, USD),          # 104 days, no buyer
    row(5, "purchase", None, "2026-12-01 08:00:00", False, ANNA, 10.0, USD),                        # no date, no supplier
    row(6, "done", "2026-01-01 08:00:00", "2026-01-01 08:00:00", A, ANNA, 999.0, USD),
    row(7, "cancel", "2026-01-01 08:00:00", "2026-01-01 08:00:00", A, ANNA, 888.0, USD),
    row(8, "draft", "2026-01-01 08:00:00", "2026-11-29 18:29:59", A, ANNA, 20.0, USD),              # 15 days old RFQ
    row(9, "sent", None, "2026-11-30 08:00:00", B, BEN, 30.0, EUR, write="2026-01-01 00:00:00"),    # 14 days: not over
    row(10, "to approve", None, "2026-12-06 08:00:00", B, BEN, 40.0, EUR, write="2026-12-14 09:59:00"),  # 8 days (fresh write_date)
    row(11, "to approve", None, "2026-12-07 08:00:00", B, BEN, 41.0, EUR, write="2026-01-01 00:00:00"),  # 7 days: not over
    row(12, "to approve", None, None, B, BEN, 42.0, EUR),                                           # no order date
    row(13, "purchase", "2026-12-10 08:00:00", "2026-12-01 08:00:00", False, False, 5.0, False,
        notes="SECRET-NOTE", access_token="TOKEN-XYZ", message_ids=[1], record_url="http://evil.example/x"),  # 4 days, nothing else
    row(14, "purchase", "2027-01-01 08:00:00", "2026-12-01 08:00:00", A, False, 7.0, USD),         # future date, no buyer
]


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv(rows=ROWS)
    yield e
    e.engine.dispose()


def ok(env, path, who="mgr.one", **params):
    r = env.get(BASE + path, who, **params)
    assert r.status_code == 200, r.text
    return r.json()


def ids(body):
    return [i["id"] for i in body["items"]]


# ======================================================================== business time and pure rules
def test_business_today_changes_at_midnight_in_kolkata():
    assert ix.business_today(datetime(2026, 12, 14, 18, 29, 59, tzinfo=timezone.utc)) == date(2026, 12, 14)
    assert ix.business_today(datetime(2026, 12, 14, 18, 30, 0, tzinfo=timezone.utc)) == date(2026, 12, 15)
    assert ix.business_today(datetime(2026, 12, 14, 0, 0, tzinfo=timezone.utc)) == date(2026, 12, 14)
    assert ix.business_today(datetime(2026, 12, 14, 12, 0)) == date(2026, 12, 14)          # a naive value is taken as UTC
    assert ix.BUSINESS_TZ_NAME == "Asia/Kolkata" and ix.BUSINESS_TZ.utcoffset(None) == timedelta(hours=5, minutes=30)


@pytest.mark.parametrize("planned, expected", [
    ("2026-12-13 18:29:59", 1),        # 23:59:59 on the 13th in Kolkata
    ("2026-12-13 18:30:00", None),     # 00:00 on the 14th = today: not passed
    ("2026-12-14 18:29:59", None),     # 23:59:59 today
    ("2026-12-14 18:30:00", None),     # tomorrow in Kolkata
    ("2026-12-12 18:30:00", 1),        # the 13th
    ("2026-12-13", 1),                 # a bare date (00:00 UTC = 05:30 IST on the 13th)
    ("2026-11-14 08:00:00", 30),
])
def test_expected_date_boundaries(planned, expected):
    assert ix.days_past_expected(O(1, planned=planned), TODAY) == expected


def test_the_day_count_follows_the_business_date_not_utc():
    # the same UTC instant is "yesterday" or "today" depending on the business date supplied
    o = O(1, planned="2026-12-13 20:00:00")                       # 01:30 IST on the 14th
    assert ix.days_past_expected(o, date(2026, 12, 14)) is None
    assert ix.days_past_expected(o, date(2026, 12, 15)) == 1


@pytest.mark.parametrize("state", ["done", "cancel", "draft", "sent", "to approve", "waiting", None])
def test_only_confirmed_open_orders_qualify(state):
    assert ix.days_past_expected(O(1, state=state, planned="2026-01-01 08:00:00"), TODAY) is None


def test_confirmed_order_without_date_does_not_qualify():
    assert ix.days_past_expected(O(1, planned=None), TODAY) is None


@pytest.mark.parametrize("days, bucket", [(1, "1-7 days"), (7, "1-7 days"), (8, "8-30 days"), (30, "8-30 days"), (31, "31-90 days"),
                                          (90, "31-90 days"), (91, "91-365 days"), (365, "91-365 days"), (366, "Over 365 days"),
                                          (5000, "Over 365 days")])
def test_ageing_bucket_boundaries(days, bucket):
    assert ix.bucket_of(days) == bucket


def test_ageing_counts_every_order_once():
    body = ix.overview([O(1, planned="2026-12-13 08:00:00"), O(2, planned="2026-12-07 08:00:00"), O(3, planned="2026-12-06 08:00:00"),
                        O(4, planned="2025-01-01 08:00:00")], TODAY)
    assert {b["bucket"]: b["count"] for b in body["ageing"]} == {"1-7 days": 2, "8-30 days": 1, "31-90 days": 0, "91-365 days": 0,
                                                                  "Over 365 days": 1}
    assert sum(b["count"] for b in body["ageing"]) == body["expected_date_passed"]["count"] == 4


@pytest.mark.parametrize("placed, expected_rule", [
    ("2026-12-07 08:00:00", False),    # 7 days: not over the limit
    ("2026-12-06 08:00:00", True),     # 8 days
    ("2026-12-06 18:30:00", False),    # 00:00 IST on the 7th: 7 days
    ("2026-12-06 18:29:59", True),     # 23:59:59 IST on the 6th: 8 days
    ("2026-12-20 08:00:00", False),    # an order date in the future never flags
])
def test_approval_threshold_is_more_than_seven_days_on_the_order_date(placed, expected_rule):
    reasons, _ = ix._reasons(O(1, state="to approve", placed=placed, buyer=ANNA), TODAY)
    assert (ix.RULE_APPROVAL in [r["rule"] for r in reasons]) is expected_rule


@pytest.mark.parametrize("state", ["draft", "sent"])
@pytest.mark.parametrize("placed, expected_rule", [("2026-11-30 08:00:00", False), ("2026-11-29 08:00:00", True),
                                                   ("2026-11-29 18:29:59", True), ("2026-11-29 18:30:00", False)])
def test_rfq_threshold_is_more_than_fourteen_days(state, placed, expected_rule):
    reasons, _ = ix._reasons(O(1, state=state, placed=placed, buyer=ANNA), TODAY)
    assert (ix.RULE_RFQ in [r["rule"] for r in reasons]) is expected_rule


def test_thresholds_are_the_agreed_values():
    assert (ix.APPROVAL_AGE_DAYS, ix.RFQ_AGE_DAYS) == (7, 14)
    assert ix.LABEL_EXPECTED_PASSED == "Expected date passed — receipt status unknown"


def test_write_date_is_never_the_age_of_an_order():
    old_write = dict(state="to approve", placed="2026-12-13 08:00:00", buyer=ANNA, write="2020-01-01 00:00:00")
    new_write = dict(old_write, write="2026-12-14 09:59:00")
    for kw in (old_write, new_write):
        assert ix._reasons(O(1, **kw), TODAY)[0] == []                        # ordered yesterday: nothing, whatever write_date says
    stale_order = dict(state="to approve", placed="2026-11-01 08:00:00", buyer=ANNA)
    for write in ("2026-12-14 09:59:00", "2020-01-01 00:00:00", None):
        reasons, _ = ix._reasons(O(1, write=write, **stale_order), TODAY)
        assert [r["rule"] for r in reasons] == [ix.RULE_APPROVAL] and reasons[0]["days"] == 43
    assert ix.order_age_days(O(1, placed=None, write="2026-12-14 09:00:00"), TODAY) is None


def test_missing_order_date_is_reported_as_not_assessable_not_flagged():
    reasons, skipped = ix._reasons(O(1, state="to approve", placed=None, buyer=ANNA), TODAY)
    assert reasons == [] and skipped == {ix.RULE_APPROVAL: True, ix.RULE_RFQ: False}
    reasons, skipped = ix._reasons(O(1, state="draft", placed=None, buyer=ANNA), TODAY)
    assert reasons == [] and skipped == {ix.RULE_APPROVAL: False, ix.RULE_RFQ: True}


def test_estimated_reasons_are_labelled_estimated_and_never_claim_an_exact_date():
    reasons, _ = ix._reasons(O(1, state="to approve", placed="2026-11-01 08:00:00", buyer=ANNA), TODAY)
    assert reasons[0]["basis"] == "Estimated" and "Estimated from the order date" in reasons[0]["text"]
    assert "not from the approval" in reasons[0]["text"]


def test_missing_buyer_applies_to_open_orders_only():
    assert ix.RULE_NO_BUYER in [r["rule"] for r in ix._reasons(O(1, state="draft", buyer=None), TODAY)[0]]
    for state in ("done", "cancel"):
        assert ix._reasons(O(1, state=state, buyer=None, planned="2026-01-01 08:00:00"), TODAY)[0] == []


def test_missing_expected_date_applies_to_confirmed_open_orders_only():
    assert ix.RULE_NO_DATE in [r["rule"] for r in ix._reasons(O(1, planned=None, buyer=ANNA), TODAY)[0]]
    for state in ("draft", "sent", "to approve", "done", "cancel"):
        assert ix.RULE_NO_DATE not in [r["rule"] for r in ix._reasons(O(1, state=state, planned=None, buyer=ANNA, placed="2026-12-13 08:00:00"), TODAY)[0]]


def test_money_is_kept_per_currency_and_missing_amounts_are_counted_not_added():
    orders = [O(1, amount="10.10", currency=USD), O(2, amount="5.05", currency=USD), O(3, amount="7", currency=EUR),
              O(4, amount=None, currency=USD), O(5, amount="1.00", currency=None)]
    rows = ix._money(orders, lambda o: True)
    by = {r["currency"]: r for r in rows}
    assert by["USD"] == {"currency_id": 2, "currency": "USD", "orders": 2, "total": "15.15", "orders_without_amount": 1}
    assert by["EUR"]["total"] == "7.00" and by[ix.UNKNOWN_CURRENCY]["currency_id"] is None
    assert len(rows) == 3                                              # nothing was converted or merged


# ======================================================================== overview endpoint
def test_overview_numbers(env):
    b = ok(env, "/overview")
    assert b["total"] == 14 and b["open"] == 12 and b["open_confirmed"] == 7
    states = {s["state"]: s["count"] for s in b["by_state"]}
    assert states == {"draft": 1, "sent": 1, "to approve": 3, "purchase": 7, "done": 1, "cancel": 1}
    assert b["unassigned_buyer"] == {"all": 3, "open": 3}
    assert b["missing_expected_date"] == {"all": 5, "open": 5, "confirmed_open": 1}
    passed = b["expected_date_passed"]
    assert passed["label"] == "Expected date passed — receipt status unknown"
    assert passed["count"] == 4 and passed["max_days"] == 104 and passed["receipt_status"] == "Unavailable"
    assert "does not mean the goods have not been received" in passed["note"]
    assert {a["bucket"]: a["count"] for a in b["ageing"]} == {"1-7 days": 2, "8-30 days": 1, "31-90 days": 0, "91-365 days": 1, "Over 365 days": 0}


def test_overview_money_is_separate_per_currency_and_never_merged(env):
    b = ok(env, "/overview")
    by = {c["currency"]: c for c in b["currency_totals"]}
    assert set(by) == {"EUR", "USD", ix.UNKNOWN_CURRENCY}
    usd, eur, unknown = by["USD"], by["EUR"], by[ix.UNKNOWN_CURRENCY]
    # confirmed = purchase + done; the cancelled 888 is excluded
    assert (usd["confirmed_orders"], usd["confirmed_total"]) == (5, "1166.50")
    assert (eur["confirmed_orders"], eur["confirmed_total"]) == (2, "500.00")
    assert (unknown["confirmed_orders"], unknown["confirmed_total"], unknown["currency_id"]) == (1, "5.00", None)
    assert (usd["open_confirmed_orders"], usd["open_confirmed_total"]) == (4, "167.50")             # done (999) is not open
    assert (usd["expected_date_passed_orders"], usd["expected_date_passed_total"]) == (2, "150.50")
    assert (eur["expected_date_passed_orders"], eur["expected_date_passed_total"]) == (1, "300.00")
    assert (unknown["expected_date_passed_orders"], unknown["expected_date_passed_total"]) == (1, "5.00")


def test_overview_meta_and_provenance(env):
    b = ok(env, "/overview")
    m = b["meta"]
    assert m["timezone"] == "Asia/Kolkata" and m["business_today"] == "2026-12-14" and m["from_cache"] is True
    assert m["as_of"] == "2026-12-14T10:00:00Z" and "not a live Odoo query" in m["data_source"]
    assert m["cache"]["state"] == "fresh" and m["cache"]["stale"] is False
    assert set(b["provenance"].values()) <= {"Odoo source", "Calculated", "Estimated", "Unavailable"}
    assert b["provenance"]["total"] == "Calculated" and b["provenance"]["receipt_status"] == "Unavailable"
    items = {u["item"] for u in b["unavailable"]}
    assert {"Receipt status and goods received", "Invoice status", "Supplier phone or e-mail", "Approval date",
            "History of delivery-date changes"} <= items


def test_a_never_synchronised_cache_is_reported_incomplete(env):
    m = ok(env, "/overview")["meta"]
    assert m["sync_state"] == "never_synced" and m["complete"] is False and m["incomplete_reasons"] == ["sync_never_synced"]


def add_run(env, status="success", minutes=-5):
    with Session(env.engine) as s:
        s.add(SyncRun(source_environment="TEST", model="purchase.order", mode="full", status=status,
                      started_at=T0 + timedelta(minutes=minutes - 5),
                      finished_at=None if status == "running" else T0 + timedelta(minutes=minutes), records_seen=14))
        s.commit()


def test_a_successful_sync_makes_the_data_complete(env):
    add_run(env)
    m = ok(env, "/overview")["meta"]
    assert m["sync_state"] == "success" and m["complete"] is True and m["incomplete_reasons"] == []


@pytest.mark.parametrize("status, reason", [("partial", "sync_partial"), ("failed", "sync_failed"), ("running", "sync_running")])
def test_unsuccessful_or_running_syncs_mark_the_data_incomplete(env, status, reason):
    add_run(env, status)
    m = ok(env, "/overview")["meta"]
    assert m["complete"] is False and reason in m["incomplete_reasons"]


def test_truncated_cache_is_flagged_on_every_endpoint(env, monkeypatch):
    from app.sync import purchase_cache
    add_run(env)
    monkeypatch.setattr(purchase_cache, "MAX_ORDERS", 10)
    for path in ("/overview", "/late", "/suppliers", "/follow-up"):
        m = ok(env, path)["meta"]
        assert m["truncated"] is True and m["record_limit"] == 10 and m["complete"] is False
        assert "record_limit_reached" in m["incomplete_reasons"]
    assert ok(env, "/overview")["total"] == 10                       # the extra rows are never counted


# ======================================================================== late endpoint
def test_late_list_order_and_content(env):
    b = ok(env, "/late")
    assert ids(b) == [4, 3, 13, 1]                                    # most days first; 2 (today) and 14 (future) are absent
    assert [i["days_elapsed"] for i in b["items"]] == [104, 30, 4, 1]
    assert b["total"] == 4 and b["pages"] == 1 and b["max_days"] == 104
    assert b["label"] == "Expected date passed — receipt status unknown"
    first = b["items"][0]
    assert first["label"] == b["label"] and first["receipt_status"] == "Unavailable"
    assert first["number"] == "P004" and first["supplier"] == {"id": 10, "name": "Alpha Ltd"} and first["buyer"] is None
    assert first["expected_date"] == "2026-09-01" and first["expected_arrival"] == "2026-09-01T08:00:00Z"
    assert first["record_url"] == "https://odoo.example.test/web#id=4&model=purchase.order&view_type=form"
    assert b["provenance"]["days_elapsed"] == "Calculated" and b["provenance"]["expected_date"] == "Calculated"
    assert b["provenance"]["receipt_status"] == "Unavailable" and b["provenance"]["expected_arrival"] == "Odoo source"
    by = {c["currency"]: c for c in b["currency_totals"]}
    assert by["USD"]["total"] == "150.50" and by["EUR"]["total"] == "300.00" and by[ix.UNKNOWN_CURRENCY]["total"] == "5.00"
    assert sum(a["count"] for a in b["ageing"]) == 4


def test_late_excludes_completed_cancelled_and_unconfirmed_orders(env):
    assert not {6, 7, 8, 9, 10, 11, 12} & set(ids(ok(env, "/late")))


def test_late_midnight_boundary_uses_asia_kolkata(env):
    assert 1 in ids(ok(env, "/late")) and 2 not in ids(ok(env, "/late"))     # 18:29:59Z vs 18:30:00Z on the 13th
    env.clock.now = datetime(2026, 12, 14, 18, 29, 59, tzinfo=timezone.utc)   # still the 14th in Kolkata
    assert ok(env, "/late")["meta"]["business_today"] == "2026-12-14" and 2 not in ids(ok(env, "/late"))
    env.clock.now = datetime(2026, 12, 14, 18, 30, 0, tzinfo=timezone.utc)    # the 15th in Kolkata: order 2 is now 1 day late
    body = ok(env, "/late")
    assert body["meta"]["business_today"] == "2026-12-15" and 2 in ids(body)
    assert {i["id"]: i["days_elapsed"] for i in body["items"]}[2] == 1 and {i["id"]: i["days_elapsed"] for i in body["items"]}[1] == 2


def test_late_filters_and_pagination(env):
    assert ids(ok(env, "/late", supplier_id=10)) == [4, 1]
    assert ids(ok(env, "/late", supplier_id=11)) == [3]
    assert ids(ok(env, "/late", user_id=5)) == [1]
    assert ids(ok(env, "/late", unassigned="true")) == [4, 13]
    assert ids(ok(env, "/late", min_days=5)) == [4, 3]
    assert ids(ok(env, "/late", supplier_id=999)) == []
    p1 = ok(env, "/late", page=1, page_size=3)
    p2 = ok(env, "/late", page=2, page_size=3)
    assert ids(p1) == [4, 3, 13] and ids(p2) == [1] and p1["pages"] == 2 and p2["total"] == 4
    assert ids(ok(env, "/late", page=9, page_size=3)) == []


@pytest.mark.parametrize("path, params", [("/late", {"page": 0}), ("/late", {"page_size": 0}), ("/late", {"page_size": 101}),
                                          ("/late", {"min_days": 0}), ("/late", {"supplier_id": 0}), ("/suppliers", {"page": 0}),
                                          ("/follow-up", {"rule": "nonsense"}), ("/follow-up", {"page_size": 1000})])
def test_bad_parameters_are_rejected(env, path, params):
    assert env.get(BASE + path, "mgr.one", **params).status_code == 422


# ======================================================================== suppliers endpoint
def test_suppliers_ranked_by_open_orders(env):
    b = ok(env, "/suppliers")
    assert [(r["rank"], r["supplier"] and r["supplier"]["name"], r["open_orders"]) for r in b["items"]] == [
        (1, "Beta GmbH", 6), (2, "Alpha Ltd", 4), (3, None, 2)]
    assert b["total_suppliers"] == 2 and b["total_groups"] == 3 and b["open_orders"] == 12 and b["open_orders_without_supplier"] == 2
    beta, alpha, none = b["items"]
    assert (beta["confirmed_open_orders"], beta["draft_orders"], beta["pending_approval_orders"], beta["expected_date_passed_orders"]) == (2, 1, 3, 1)
    assert (alpha["confirmed_open_orders"], alpha["draft_orders"], alpha["expected_date_passed_orders"]) == (3, 1, 2)
    assert beta["currency_totals"] == [{"currency_id": 1, "currency": "EUR", "orders": 6, "total": "653.00", "orders_without_amount": 0}]
    assert alpha["currency_totals"] == [{"currency_id": 2, "currency": "USD", "orders": 4, "total": "177.50", "orders_without_amount": 0}]
    assert {c["currency"]: c["total"] for c in none["currency_totals"]} == {"USD": "10.00", ix.UNKNOWN_CURRENCY: "5.00"}
    assert b["provenance"]["supplier_contact"] == "Unavailable"


def test_suppliers_exclude_closed_orders_and_invent_no_contact_details(env):
    b = ok(env, "/suppliers")
    text = json.dumps(b)
    assert "999.00" not in text and "888.00" not in text                                 # done and cancelled values are not pending
    for r in b["items"]:
        assert set(r) == {"rank", "supplier", "open_orders", "confirmed_open_orders", "draft_orders", "pending_approval_orders",
                          "expected_date_passed_orders", "currency_totals"}
        assert set(r["supplier"] or {"id": 0, "name": ""}) == {"id", "name"}            # id and display name only


def test_suppliers_pagination(env):
    p = ok(env, "/suppliers", page=2, page_size=2)
    assert [r["rank"] for r in p["items"]] == [3] and p["pages"] == 2


# ======================================================================== follow-up endpoint
def test_follow_up_list_reasons_and_order(env):
    b = ok(env, "/follow-up")
    assert ids(b) == [4, 13, 3, 8, 10, 1, 5, 14] and b["total"] == 8
    assert b["rule_counts"] == {"expected_date_passed": 4, "approval_over_7_days": 1, "rfq_over_14_days": 1, "missing_buyer": 3,
                                "missing_expected_date": 1}
    assert b["not_assessable"] == {"approval_over_7_days": 1, "rfq_over_14_days": 0}
    assert b["thresholds"] == {"approval_days": 7, "rfq_days": 14}
    by_id = {i["id"]: i for i in b["items"]}
    assert [r["rule"] for r in by_id[4]["reasons"]] == ["expected_date_passed", "missing_buyer"]
    assert [(r["rule"], r["basis"], r["days"]) for r in by_id[10]["reasons"]] == [("approval_over_7_days", "Estimated", 8)]
    assert [(r["rule"], r["basis"], r["days"]) for r in by_id[8]["reasons"]] == [("rfq_over_14_days", "Estimated", 15)]
    assert by_id[3]["reasons"][0]["basis"] == "Calculated" and by_id[3]["reasons"][0]["days"] == 30
    assert all(r["text"] for i in b["items"] for r in i["reasons"])
    assert "Estimated from the order date" in by_id[10]["reasons"][0]["text"] and "age_note" in b


def test_follow_up_ignores_write_date_and_thresholds_are_strict(env):
    got = set(ids(ok(env, "/follow-up")))
    assert 10 in got                            # 8 days old although it was edited a minute ago
    assert 11 not in got and 9 not in got       # exactly 7 and 14 days: not over, although their write_date is ancient
    assert 12 not in got                        # no order date: cannot be assessed
    assert {2, 6, 7} & got == set()             # not late, completed, cancelled


def test_follow_up_who_to_contact_uses_only_cached_names(env):
    by_id = {i["id"]: i for i in ok(env, "/follow-up")["items"]}
    assert by_id[3]["who_to_contact"] == {"buyer": {"id": 6, "name": "Buyer Ben"}, "buyer_note": None,
                                          "supplier": {"id": 11, "name": "Beta GmbH"}, "supplier_contact": "Unavailable"}
    assert by_id[4]["who_to_contact"]["buyer"] is None and "No responsible buyer" in by_id[4]["who_to_contact"]["buyer_note"]
    assert by_id[13]["who_to_contact"]["supplier"] is None


def test_follow_up_rule_filter_and_other_filters(env):
    assert ids(ok(env, "/follow-up", rule="missing_buyer")) == [4, 13, 14]
    assert ids(ok(env, "/follow-up", rule="expected_date_passed")) == [4, 13, 3, 1]
    assert ids(ok(env, "/follow-up", rule="approval_over_7_days")) == [10]
    assert ids(ok(env, "/follow-up", rule="rfq_over_14_days")) == [8]
    assert ids(ok(env, "/follow-up", rule="missing_expected_date")) == [5]
    assert ids(ok(env, "/follow-up", supplier_id=11)) == [3, 10]
    assert ids(ok(env, "/follow-up", unassigned="true")) == [4, 13, 14]
    assert ids(ok(env, "/follow-up", page=2, page_size=3)) == [8, 10, 1]


# ======================================================================== null values
def test_null_and_malformed_values_never_break_the_endpoints(fast_hasher):
    rows = [row(1, "purchase"), row(2, "purchase", planned="not a date", placed="x", supplier=[0, "bad"], user="nobody", amount="abc"),
            row(3, None, amount=True), row(4, "purchase", planned="2026-12-01 08:00:00", amount=None, currency=[1, "EUR"]),
            row(5, "to approve", supplier=[9, "S"], user=[9, "U"])]
    e = PurchaseEnv(rows=rows)
    try:
        for path in ("/overview", "/late", "/suppliers", "/follow-up"):
            ok(e, path)
        assert ids(ok(e, "/late")) == [4]
        assert ok(e, "/late")["items"][0]["amount_total"] is None
        eur = {c["currency"]: c for c in ok(e, "/overview")["currency_totals"]}["EUR"]
        assert eur["confirmed_total"] == "0.00" and eur["confirmed_orders_without_amount"] == 1
    finally:
        e.engine.dispose()


def test_an_empty_cache_gives_empty_but_valid_answers(fast_hasher):
    e = PurchaseEnv(rows=[])
    try:
        o = ok(e, "/overview")
        assert o["total"] == 0 and o["expected_date_passed"]["count"] == 0 and o["currency_totals"] == []
        assert ok(e, "/late")["items"] == [] and ok(e, "/suppliers")["items"] == [] and ok(e, "/follow-up")["items"] == []
        assert ok(e, "/late")["pages"] == 0
    finally:
        e.engine.dispose()


# ======================================================================== access control
PATHS = ("/overview", "/late", "/suppliers", "/follow-up")


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("who", ["mgr.one", "admin.one", "purchase.user"])
def test_purchase_capable_users_can_read(env, path, who):
    assert env.get(BASE + path, who).status_code == 200


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("who", ["project.user", "maintenance.user", "quality.user", "helpdesk.user"])
def test_other_departments_are_denied_and_audited(env, path, who):
    before = len(env.audit("access_denied"))
    r = env.get(BASE + path, who)
    assert r.status_code == 403 and r.json() == {"detail": "Forbidden"}
    assert len(env.audit("access_denied")) == before + 1


@pytest.mark.parametrize("path", PATHS)
def test_unauthenticated_requests_get_401(env, path):
    assert env.client.get(BASE + path).status_code == 401
    assert env.client.get(BASE + path, headers={"Authorization": "Bearer nonsense"}).status_code == 401


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_no_write_methods_exist(env, path, method):
    r = getattr(env.client, method)(BASE + path, headers=env.headers("mgr.one", MGMT_PW))
    assert r.status_code == 405


def test_responses_are_not_cacheable_and_leak_nothing(env):
    for path in PATHS:
        r = env.get(BASE + path, "mgr.one")
        assert r.headers["cache-control"] == "no-store"
        assert not any(marker in r.text for marker in SECRET_MARKERS)
        assert "999.00" not in r.text or path == "/overview"


def test_only_get_routes_exist_under_the_intelligence_prefix(env):
    paths = {p: set(ops) for p, ops in env.app.openapi()["paths"].items() if p.startswith("/purchases/intelligence")}
    assert paths == {BASE + p: {"get"} for p in PATHS + ("/attention", "/follow-up/people")}      # 7B.1c added /attention, 7B.3 added /follow-up/people


# ======================================================================== existing API compatibility
def test_existing_endpoints_still_agree_with_the_new_overview(env):
    old = env.get("/purchases/summary").json()
    new = ok(env, "/overview")
    assert old["total"] == new["total"] == 14 and old["open"] == new["open"] and old["unassigned"] == new["unassigned_buyer"]["all"]
    assert [s["count"] for s in env.get("/purchases/status-distribution").json()] == [s["count"] for s in new["by_state"]]
    page = env.get("/purchases", page_size=100).json()
    assert page["total"] == 14 and page["truncated"] is False
    assert env.get("/purchases/4").json()["number"] == "P004"
    assert env.get("/purchases/intelligence").status_code in (404, 422)       # no route of that exact name
