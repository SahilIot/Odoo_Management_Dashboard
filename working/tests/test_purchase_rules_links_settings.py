"""Stage B unit tests: business rules, the Odoo web-address setting and the record-link builder. Pure and offline."""
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.config import ConfigError
from app.core.settings import load_dashboard_settings, validate_web_link_base
from app.purchases import rules, service
from app.purchases.links import LINK_NOT_CONFIGURED, MODEL, build_purchase_url
from app.sync import approved_fields

SECRET = "x" * 8 + "abcdefghijklmnopqrstuvwxyz0123456789"
DEV_DB = "postgresql+psycopg://dashboard_app@localhost:5432/odoo_dashboard_dev"


def env(**extra):
    return {"DASHBOARD_JWT_SECRET": SECRET, **extra}


# ---- state rules ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("state,group", [("draft", "draft"), ("sent", "draft"), ("to approve", "pending_approval"), ("purchase", "confirmed"),
                                         ("done", "confirmed"), ("cancel", "cancelled"), ("waiting", "other"), ("", "other"), (None, "other"),
                                         (5, "other"), ("DRAFT", "other"), ("Purchase", "other")])
def test_state_groups_match_the_approved_definition(state, group):
    assert rules.group_of(state) == group


@pytest.mark.parametrize("state,closed", [("done", True), ("cancel", True), ("draft", False), ("sent", False), ("to approve", False),
                                          ("purchase", False), ("waiting", False), (None, False), ("", False), (7, False)])
def test_closed_is_only_done_or_cancel_everything_else_is_open(state, closed):
    assert rules.is_closed(state) is closed and rules.is_open(state) is (not closed)


def test_the_state_table_is_exactly_the_approved_one():
    assert rules.STATE_GROUP == {"draft": "draft", "sent": "draft", "to approve": "pending_approval", "purchase": "confirmed",
                                 "done": "confirmed", "cancel": "cancelled"}
    assert rules.CLOSED_STATES == {"done", "cancel"}


def test_receipt_and_invoice_status_play_no_part():
    assert "receipt_status" not in approved_fields.APPROVED_FIELDS["purchase.order"]
    assert "invoice_status" not in approved_fields.APPROVED_FIELDS["purchase.order"]
    row = SimpleNamespace(odoo_id=3, odoo_write_date=None, data={"id": 3, "name": "X", "state": "purchase", "receipt_status": "full",
                                                                  "invoice_status": "invoiced"})
    assert service.to_order(row).is_open is True


@pytest.mark.parametrize("value,expected", [([3, "Name"], (3, "Name")), ((3, "Name"), (3, "Name")), (False, None), (None, None), ([0, "x"], None),
                                            ([-1, "x"], None), ([True, "x"], None), (["3", "x"], None), ([3], None), ([3, "x", "y"], None),
                                            ([3, 4], None), ({"id": 3}, None), ("x", None), (3, None)])
def test_relation_pairs_keep_only_id_and_display_name(value, expected):
    assert rules.relation_pair(value) == expected


def test_relation_pairs_cap_the_display_name_length():
    assert len(rules.relation_pair([1, "n" * 1000])[1]) == rules.MAX_NAME_LENGTH


@pytest.mark.parametrize("value,ok", [("2026-12-01 10:00:00", True), ("2026-12-01", True), ("2026-12-01T10:00:00", False), ("", False), (None, False),
                                      (False, False), (20261201, False), ("2026-13-01 00:00:00", False), ("01/12/2026", False)])
def test_odoo_datetimes_are_parsed_strictly_as_utc(value, ok):
    parsed = rules.parse_odoo_datetime(value)
    assert (parsed is not None) is ok
    if ok:
        assert parsed.tzinfo == timezone.utc


@pytest.mark.parametrize("value,expected", [(100, Decimal("100.00")), (100.5, Decimal("100.50")), ("12.345", Decimal("12.34")), (0.1 + 0.2, Decimal("0.30")),
                                            (True, None), (False, None), (None, None), ("abc", None), (float("nan"), None), (float("inf"), None), ([1], None)])
def test_amounts_are_exact_decimals_or_none(value, expected):
    assert rules.parse_amount(value) == expected


@pytest.mark.parametrize("value,ok", [(1, True), (2_147_483_647, True), (0, False), (-1, False), (2_147_483_648, False), (True, False),
                                      ("5", False), (5.0, False), (None, False)])
def test_record_id_validation(value, ok):
    assert rules.valid_record_id(value) is ok


# ---- service units --------------------------------------------------------------------------------------------------------
def order(oid, state, amount, currency=None, user=(1, "u")):
    return service.Order(oid, f"P{oid}", None, None, None, user, state, Decimal(amount) if amount is not None else None, currency, None)


def test_summary_sums_confirmed_value_per_currency_without_conversion():
    usd, eur = (2, "USD"), (1, "EUR")
    s = service.summarize([order(1, "purchase", "10.10", usd), order(2, "done", "5.05", usd), order(3, "purchase", "7.00", eur),
                           order(4, "cancel", "999", usd), order(5, "draft", "1", usd), order(6, "purchase", None, usd)])
    assert s["confirmed_value_by_currency"] == [{"currency_id": 1, "currency": "EUR", "confirmed_orders": 1, "confirmed_total": "7.00"},
                                                {"currency_id": 2, "currency": "USD", "confirmed_orders": 2, "confirmed_total": "15.15"}]
    assert (s["total"], s["confirmed"], s["cancelled"], s["draft"]) == (6, 4, 1, 1)      # order 6 has no amount: counted, not summed


def test_two_currencies_with_the_same_code_but_different_ids_stay_separate():
    s = service.summarize([order(1, "purchase", "1", (1, "USD")), order(2, "purchase", "2", (9, "USD"))])
    assert len(s["confirmed_value_by_currency"]) == 2


def test_decimal_sums_do_not_drift():
    s = service.summarize([order(i, "purchase", "0.10", (1, "USD")) for i in range(1, 11)])
    assert s["confirmed_value_by_currency"][0]["confirmed_total"] == "1.00"


def test_to_order_keeps_only_approved_fields():
    row = SimpleNamespace(odoo_id=5, odoo_write_date="2026-12-01 00:00:00", data={"id": 5, "name": "P5", "state": "draft", "notes": "N", "access_token": "T"})
    o = service.to_order(row)
    assert not hasattr(o, "notes") and not hasattr(o, "access_token") and o.number == "P5"
    assert o.write_date == datetime(2026, 12, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize("bad", [0, -1, True, None, "5", 2**31])
def test_to_order_skips_rows_with_an_invalid_external_id(bad):
    assert service.to_order(SimpleNamespace(odoo_id=bad, odoo_write_date=None, data={"name": "x"})) is None


def test_to_order_tolerates_non_dict_data():
    assert service.to_order(SimpleNamespace(odoo_id=5, odoo_write_date=None, data=None)).number is None


def test_filters_unit():
    items = [order(1, "draft", "1"), order(2, "purchase", "1", user=None)]
    page, total = service.list_orders(items, service.Filters(unassigned=True), page=1, page_size=10)
    assert [o.id for o in page] == [2] and total == 1
    page, total = service.list_orders(items, service.Filters(date_from=date(2026, 1, 1)), page=1, page_size=10)
    assert page == [] and total == 0


# ---- the Odoo web-address setting -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("value,expected", [("http://192.168.1.4:8080", "http://192.168.1.4:8080"), ("https://odoo.example.test", "https://odoo.example.test"),
                                            ("https://odoo.example.test/", "https://odoo.example.test"), ("HTTPS://ODOO.Example.test:8443", "https://odoo.example.test:8443"),
                                            ("http://[::1]:8069", "http://[::1]:8069"), ("http://localhost", "http://localhost")])
def test_valid_web_addresses_are_normalised(value, expected):
    assert validate_web_link_base(value) == expected


@pytest.mark.parametrize("value", ["", " ", "odoo.example.test", "//odoo.example.test", "ftp://odoo.example.test", "javascript:alert(1)", "file:///etc/passwd",
                                   "data:text/html,x", "https://odoo.example.test/odoo", "https://odoo.example.test/web", "https://odoo.example.test/?a=1",
                                   "https://odoo.example.test/#x", "https://user@odoo.example.test", "https://user:pw@odoo.example.test",
                                   "https://odoo.example.test@evil.example", "https://odoo.example.test:0", "https://odoo.example.test:99999",
                                   "https://odoo.example.test:abc", "https://odoo .example.test", " https://odoo.example.test", "https://odoo.example.test ",
                                   "https://odoo.example.test\n", "https://odoo.example.test;x", "https://odoo.example.test\\evil", "https://odoo.example.test%2f",
                                   "https://" + "a" * 250, "https://ödoo.example.test", None, 5, b"https://x"])
def test_everything_else_is_refused(value):
    with pytest.raises(ConfigError):
        validate_web_link_base(value)


def test_production_requires_https():
    with pytest.raises(ConfigError, match="https"):
        validate_web_link_base("http://odoo.example.test", require_https=True)
    assert validate_web_link_base("https://odoo.example.test", require_https=True)
    url = "postgresql+psycopg://u@db.company.example/d?sslmode=verify-full"
    with pytest.raises(ConfigError):
        load_dashboard_settings({"DASHBOARD_JWT_SECRET": SECRET, "DASHBOARD_ENV": "production", "DASHBOARD_PROD_DATABASE_URL": url,
                                 "DASHBOARD_ODOO_WEB_URL": "http://odoo.example.test"})
    s = load_dashboard_settings({"DASHBOARD_JWT_SECRET": SECRET, "DASHBOARD_ENV": "production", "DASHBOARD_PROD_DATABASE_URL": url,
                                 "DASHBOARD_ODOO_WEB_URL": "https://odoo.example.test"})
    assert s.web_link_base == "https://odoo.example.test"


def test_the_setting_is_optional_blank_means_not_configured_and_is_loaded_from_the_mapping_only():
    assert load_dashboard_settings(env()).web_link_base is None
    assert load_dashboard_settings(env(DASHBOARD_ODOO_WEB_URL="  ")).web_link_base is None
    assert load_dashboard_settings(env(DASHBOARD_ODOO_WEB_URL="http://192.168.1.4:8080/")).web_link_base == "http://192.168.1.4:8080"


def test_an_invalid_value_fails_the_settings_load_without_echoing_it():
    with pytest.raises(ConfigError) as e:
        load_dashboard_settings(env(DASHBOARD_ODOO_WEB_URL="https://user:hunter2@odoo.example.test/x"))
    assert "hunter2" not in str(e.value)


def test_the_web_address_is_a_separate_setting_from_the_odoo_connection_settings():
    s = load_dashboard_settings(env(DASHBOARD_ODOO_WEB_URL="http://192.168.1.4:8080", ODOO_URL="http://other.example:8069"))
    assert s.web_link_base == "http://192.168.1.4:8080"
    assert "other.example" not in repr(s) and "192.168.1.4" not in repr(s)
    with pytest.raises(ConfigError):
        load_dashboard_settings(env(DASHBOARD_ODOO_WEB_URLL="https://x"))             # a typo is still refused by name


def test_the_template_variable_list_is_unchanged_and_the_new_name_is_only_optional():
    from app.core import settings as ds
    assert "DASHBOARD_ODOO_WEB_URL" in ds.OPTIONAL_VARIABLES and "DASHBOARD_ODOO_WEB_URL" not in ds.KNOWN_VARIABLES


# ---- link builder ---------------------------------------------------------------------------------------------------------
BASE = "https://odoo.example.test"


@pytest.mark.parametrize("rid", [1, 7, 42, 123456, 2_147_483_647])
def test_link_for_a_valid_id(rid):
    assert build_purchase_url(BASE, rid) == f"{BASE}/web#id={rid}&model=purchase.order&view_type=form"


def test_link_normalises_the_base_and_uses_the_fixed_model():
    assert build_purchase_url("https://odoo.example.test/", 5) == f"{BASE}/web#id=5&model=purchase.order&view_type=form"
    assert MODEL == "purchase.order"
    assert build_purchase_url("http://192.168.1.4:8080", 9) == "http://192.168.1.4:8080/web#id=9&model=purchase.order&view_type=form"


@pytest.mark.parametrize("rid", [0, -1, -999, True, False, None, "5", "5; drop", "../5", 5.0, 5.5, 2**31, [5], {"id": 5}, b"5", float("nan")])
def test_invalid_ids_produce_no_link(rid):
    assert build_purchase_url(BASE, rid) is None


@pytest.mark.parametrize("base", [None, "", "javascript:alert(1)", "https://odoo.example.test/path", "https://u:p@odoo.example.test", "ftp://x",
                                  "//odoo.example.test", "https://odoo.example.test?x=1", "not a url", 5, "https://odoo.example.test#frag"])
def test_an_invalid_or_missing_base_produces_no_link_and_never_falls_back(base):
    assert build_purchase_url(base, 5) is None


def test_the_link_contains_only_the_expected_characters():
    import re
    for rid in (1, 99, 2_147_483_647):
        url = build_purchase_url(BASE, rid)
        assert re.fullmatch(r"https://odoo\.example\.test/web#id=\d+&model=purchase\.order&view_type=form", url)


def test_the_not_configured_message_is_useful():
    assert "DASHBOARD_ODOO_WEB_URL" in LINK_NOT_CONFIGURED and "disabled" in LINK_NOT_CONFIGURED
