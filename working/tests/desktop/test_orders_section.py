"""Stage 7B.4 desktop tests: the All purchase orders section. Offscreen Qt. The backend is the REAL FastAPI app on in-memory SQLite with
synthetic orders, reached through an in-process proxy (no Odoo, no network, no PostgreSQL). The business "today" is fixed at 2026-12-14."""
import re
import threading
from datetime import date
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QLabel

from desktop.api.client import ApiClient
from desktop.api.errors import RejectedRequest
from desktop.ui import orders_section as os_, theme
from desktop.ui.orders_section import OrdersSection
from desktop.ui.purchase_analytics_page import PurchaseAnalyticsPage
from desktop.ui.widgets import apply_theme_tree
from desktop.workers import TaskRunner
from tests.auth_support import fast_hasher  # noqa: F401
from tests.desktop.conftest import BASE
from tests.desktop.intelligence_support import Proxy
from tests.purchase_support import PurchaseEnv
from tests.test_purchase_intelligence import ROWS

ROOT = Path(__file__).resolve().parents[2]
LIST, OPTIONS = "/purchases", "/purchases/options"
TODAY = date(2026, 12, 14)
THEMES = pytest.mark.parametrize("name", theme.THEME_NAMES)
DEFAULT = ["P011", "P010", "P014", "P013", "P005", "P002", "P001", "P009", "P008", "P003", "P004", "P007", "P006", "P012"]


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv(rows=ROWS)
    yield e
    e.engine.dispose()


@pytest.fixture
def runner(qtbot):
    r = TaskRunner()
    yield r
    r.shutdown()


@pytest.fixture
def make(qtbot, runner):
    def factory(env, proxy=None, name="light", width=1200, opener=None):
        proxy = proxy or Proxy(env)
        api = ApiClient(BASE, http_client=proxy.http())
        api._set_token("synthetic-test-token")
        opened = []
        s = OrdersSection(theme.get_tokens(name), api, runner, today_fn=lambda: TODAY,
                          opener=opener or (lambda url: opened.append(url) or True))
        qtbot.addWidget(s)
        s.resize(width, 1400)
        s.show()
        s.proxy, s.opened = proxy, opened
        return s
    return factory


def column(s, c):
    return [s.table.item(r, c).text() for r in range(s.table.rowCount())]


def load(qtbot, s):
    s.ensure_loaded()
    qtbot.waitUntil(lambda: s.loaded and not s.loading and s.table.rowCount() > 0, timeout=8000)
    return s


def applied(qtbot, s, numbers):
    s.apply_filters()
    qtbot.waitUntil(lambda: column(s, 0) == numbers, timeout=8000)


def pick(combo, text):
    index = combo.findText(text)
    assert index >= 0, text
    combo.setCurrentIndex(index)


def banner_kinds(s):
    return [s.banners.itemAt(i).widget().kind for i in range(s.banners.count())]


# ======================================================================== loading and the list
def test_nothing_is_requested_until_loaded_and_loading_happens_once(qtbot, env, make):
    s = make(env)
    assert s.proxy.requests == [] and s.table.rowCount() == 0
    load(qtbot, s)
    s.ensure_loaded()
    qtbot.wait(100)
    assert sorted(p for p, _ in s.proxy.requests) == [LIST, OPTIONS] and set(s.proxy.methods) == {"GET"}
    assert s.proxy.params(LIST) == [{"page": "1", "page_size": "25", "date_field": "order", "sort": "order_date", "direction": "desc"}]


def test_every_order_is_listed_newest_first_with_its_facts(qtbot, env, make):
    s = load(qtbot, make(env))
    assert column(s, 0) == DEFAULT and s.page_label.text() == "Page 1 of 1  |  14 order(s)"
    first = {h: s.table.item(0, i).text() for i, h in enumerate(os_.HEADERS)}
    assert first["Supplier"] == "Beta GmbH" and first["Buyer"] == "Buyer Ben" and first["Status"] == "To Approve"
    assert first["Order date (IST)"] == "2026-12-07" and first["Expected date (IST)"] == os_.DASH and first["Amount"] == "EUR 41.00"
    no_supplier = {h: s.table.item(DEFAULT.index("P005"), i).text() for i, h in enumerate(os_.HEADERS)}
    assert no_supplier["Supplier"] == "No supplier" and no_supplier["Amount"] == "USD 10.00"
    assert column(s, 2)[DEFAULT.index("P004")] == "Not assigned"
    assert s.status_label.text() == "14 purchase order(s) in the cache."


def test_schedule_column_is_calculated_only_for_confirmed_open_orders(qtbot, env, make):
    s = load(qtbot, make(env))
    status = dict(zip(column(s, 0), column(s, 7)))
    assert status["P001"] == "Date passed (1 d ago)" and status["P003"] == "Date passed (30 d ago)"
    assert status["P004"] == "Date passed (104 d ago)" and status["P013"] == "Date passed (4 d ago)"
    assert status["P002"] == "Approaching (today)" and status["P014"] == "Scheduled (18 d)" and status["P005"] == "No scheduled date"
    assert status["P006"] == "Closed" and status["P007"] == "Closed"
    assert status["P008"] == os_.DASH and status["P011"] == os_.DASH                    # RFQ and awaiting approval: no delivery schedule yet
    assert not any("late" in v.lower() or "unreceived" in v.lower() or "received" in v.lower().replace("receipt", "") for v in status.values())


def test_the_order_age_column_is_separate_from_the_schedule(qtbot, env, make):
    s = load(qtbot, make(env))
    age = dict(zip(column(s, 0), column(s, 5)))
    assert age["P011"] == "7" and age["P010"] == "8" and age["P003"] == "43" and age["P004"] == "135"
    assert age["P012"] == os_.DASH                                                       # no order date: never aged
    assert age["P002"] == "13" and dict(zip(column(s, 0), column(s, 7)))["P002"] == "Approaching (today)"   # old but not delayed


def test_the_notes_never_call_an_order_late_or_unreceived(qtbot, env, make):
    s = load(qtbot, make(env))
    assert "not a finding that an order is late" in os_.DELAY_NOTE and "separately from any delivery date" in os_.DELAY_NOTE and "Receipt status is unknown" in os_.DELAY_NOTE
    assert "never added together or converted" in os_.AMOUNT_NOTE
    assert [n.text_label.text() for n in s.notes] == [os_.DELAY_NOTE, os_.AMOUNT_NOTE]
    assert "late" not in os_.HEADERS and not any("late" in h.lower().split() for h in os_.HEADERS)


def test_the_supplier_and_buyer_filters_are_filled_from_the_options(qtbot, env, make):
    s = load(qtbot, make(env))
    qtbot.waitUntil(lambda: s.supplier_combo.count() == 3, timeout=8000)
    assert [s.supplier_combo.itemText(i) for i in range(3)] == ["All suppliers", "Alpha Ltd", "Beta GmbH"]
    assert [s.buyer_combo.itemText(i) for i in range(4)] == ["All buyers", "No buyer assigned", "Buyer Anna", "Buyer Ben"]


def test_an_empty_cache_shows_an_honest_empty_state(qtbot, fast_hasher, make):
    e = PurchaseEnv(rows=[])
    try:
        s = make(e)
        s.ensure_loaded()
        qtbot.waitUntil(lambda: s.empty_state.isVisible(), timeout=8000)
        assert "No purchase orders are in the cached data" in s.empty_state.text_label.text() and not s.table.isVisible()
        assert s.page_label.text() == "Page 1 of 1  |  0 order(s)"
    finally:
        e.engine.dispose()


# ======================================================================== search and filters
def test_search_matches_the_order_number(qtbot, env, make):
    s = load(qtbot, make(env))
    s.search_edit.setText("  p01 ")
    applied(qtbot, s, ["P011", "P010", "P014", "P013", "P012"])
    assert s.proxy.params(LIST)[-1]["search"] == "p01" and s.status_label.text() == "5 purchase order(s) match."


def test_the_search_box_is_limited_to_64_characters(qtbot, env, make):
    s = make(env)
    s.search_edit.setText("x" * 200)
    assert len(s.search_edit.text()) == 64


def test_status_filter(qtbot, env, make):
    s = load(qtbot, make(env))
    pick(s.status_combo, "Cancelled")
    applied(qtbot, s, ["P007"])
    assert s.proxy.params(LIST)[-1]["group"] == "cancelled"
    pick(s.status_combo, "Closed orders")
    applied(qtbot, s, ["P007", "P006"])


def test_supplier_filter(qtbot, env, make):
    s = load(qtbot, make(env))
    qtbot.waitUntil(lambda: s.supplier_combo.count() == 3, timeout=8000)
    pick(s.supplier_combo, "Beta GmbH")
    applied(qtbot, s, ["P011", "P010", "P002", "P009", "P003", "P012"])
    assert s.proxy.params(LIST)[-1]["supplier_id"] == "11"


def test_buyer_filter_and_the_no_buyer_choice(qtbot, env, make):
    s = load(qtbot, make(env))
    qtbot.waitUntil(lambda: s.buyer_combo.count() == 4, timeout=8000)
    pick(s.buyer_combo, "No buyer assigned")
    applied(qtbot, s, ["P014", "P013", "P004"])
    last = s.proxy.params(LIST)[-1]
    assert last["unassigned"] == "true" and "user_id" not in last
    pick(s.buyer_combo, "Buyer Anna")
    applied(qtbot, s, ["P005", "P001", "P008", "P007", "P006"])
    last = s.proxy.params(LIST)[-1]
    assert last["user_id"] == "5" and "unassigned" not in last


def test_date_filters_by_order_or_expected_date(qtbot, env, make):
    s = load(qtbot, make(env))
    pick(s.date_field_combo, "Expected date")
    s.date_from.setDate(QDate(2026, 12, 1))
    s.date_to.setDate(QDate(2026, 12, 31))
    applied(qtbot, s, ["P013", "P002", "P001"])
    last = s.proxy.params(LIST)[-1]
    assert (last["date_field"], last["date_from"], last["date_to"]) == ("expected", "2026-12-01", "2026-12-31")


def test_a_backwards_date_range_is_refused_without_a_request(qtbot, env, make):
    s = load(qtbot, make(env))
    before = len(s.proxy.requests)
    s.date_from.setDate(QDate(2026, 12, 20))
    s.date_to.setDate(QDate(2026, 12, 1))
    s.apply_filters()
    assert s.filter_message.isVisible() and "after" in s.filter_message.text() and len(s.proxy.requests) == before


def test_filters_combine_and_clear_restores_everything(qtbot, env, make):
    s = load(qtbot, make(env))
    qtbot.waitUntil(lambda: s.supplier_combo.count() == 3, timeout=8000)
    pick(s.supplier_combo, "Alpha Ltd")
    pick(s.status_combo, "Open orders")
    s.search_edit.setText("P00")
    applied(qtbot, s, ["P001", "P008", "P004"])
    s.clear_filters()
    qtbot.waitUntil(lambda: column(s, 0) == DEFAULT, timeout=8000)
    assert s.search_edit.text() == "" and s.supplier_combo.currentIndex() == 0 and s.status_combo.currentIndex() == 0
    assert s.proxy.params(LIST)[-1] == {"page": "1", "page_size": "25", "date_field": "order", "sort": "order_date", "direction": "desc"}


def test_no_match_shows_a_filter_specific_empty_state(qtbot, env, make):
    s = load(qtbot, make(env))
    s.search_edit.setText("zzz")
    s.apply_filters()
    qtbot.waitUntil(lambda: s.empty_state.isVisible(), timeout=8000)
    assert "matches the search and filters" in s.empty_state.text_label.text() and not s.table.isVisible()
    assert s.page_label.text() == "Page 1 of 1  |  0 order(s)"


# ======================================================================== sorting and paging
def test_the_sort_boxes_sort_on_the_server(qtbot, env, make):
    s = load(qtbot, make(env))
    pick(s.sort_combo, "Order number")
    pick(s.direction_combo, "Oldest / lowest first")
    applied(qtbot, s, [f"P{i:03d}" for i in range(1, 15)])
    last = s.proxy.params(LIST)[-1]
    assert (last["sort"], last["direction"]) == ("number", "asc")


def test_clicking_a_column_heading_sorts_and_clicking_again_reverses(qtbot, env, make):
    s = load(qtbot, make(env))
    s.table.horizontalHeader().sectionClicked.emit(os_.SORT_HEADER["supplier"])
    qtbot.waitUntil(lambda: s.proxy.params(LIST)[-1].get("sort") == "supplier", timeout=8000)
    qtbot.waitUntil(lambda: column(s, 1)[-2:] == ["No supplier", "No supplier"], timeout=8000)
    assert s.proxy.params(LIST)[-1]["direction"] == "asc" and column(s, 1)[0] == "Alpha Ltd"
    assert s.table.horizontalHeader().sortIndicatorSection() == os_.SORT_HEADER["supplier"]
    s.table.horizontalHeader().sectionClicked.emit(os_.SORT_HEADER["supplier"])
    qtbot.waitUntil(lambda: s.proxy.params(LIST)[-1].get("direction") == "desc", timeout=8000)
    qtbot.waitUntil(lambda: column(s, 1)[0] == "Beta GmbH", timeout=8000)
    assert column(s, 1)[-2:] == ["No supplier", "No supplier"]                       # missing values stay last in both directions


def test_columns_that_cannot_be_sorted_do_nothing(qtbot, env, make):
    s = load(qtbot, make(env))
    before = len(s.proxy.requests)
    for column_index in (os_.HEADERS.index("Order age (days)"), os_.HEADERS.index("Amount"), os_.HEADERS.index("Schedule")):
        s.table.horizontalHeader().sectionClicked.emit(column_index)
    qtbot.wait(100)
    assert len(s.proxy.requests) == before


def test_paging_is_server_side_and_keeps_the_filters_and_sort(qtbot, env, make, monkeypatch):
    monkeypatch.setattr(os_, "PAGE_SIZE", 5)
    s = load(qtbot, make(env))
    assert s.pages == 3 and column(s, 0) == DEFAULT[:5] and not s.prev_button.isEnabled() and s.next_button.isEnabled()
    pick(s.sort_combo, "Order number")
    pick(s.direction_combo, "Oldest / lowest first")
    applied(qtbot, s, [f"P{i:03d}" for i in range(1, 6)])
    s.next_button.click()
    qtbot.waitUntil(lambda: column(s, 0) == [f"P{i:03d}" for i in range(6, 11)], timeout=8000)
    assert s.proxy.params(LIST)[-1] == {"page": "2", "page_size": "5", "date_field": "order", "sort": "number", "direction": "asc"}
    assert s.page_label.text() == "Page 2 of 3  |  14 order(s)"
    s.next_button.click()
    qtbot.waitUntil(lambda: column(s, 0) == ["P011", "P012", "P013", "P014"], timeout=8000)
    assert not s.next_button.isEnabled() and s.prev_button.isEnabled()


def test_changing_the_filters_returns_to_page_one(qtbot, env, make, monkeypatch):
    monkeypatch.setattr(os_, "PAGE_SIZE", 5)
    s = load(qtbot, make(env))
    s.next_button.click()
    qtbot.waitUntil(lambda: column(s, 0) == DEFAULT[5:10], timeout=8000)
    pick(s.status_combo, "Open orders")
    s.apply_filters()
    qtbot.waitUntil(lambda: s.proxy.params(LIST)[-1].get("group") == "open" and column(s, 0) == DEFAULT[:5], timeout=8000)
    assert s.proxy.params(LIST)[-1]["page"] == "1" and s.page == 1


def test_a_slow_old_page_answer_cannot_overwrite_a_newer_list(qtbot, env, make, runner, monkeypatch):
    monkeypatch.setattr(os_, "PAGE_SIZE", 5)
    proxy = Proxy(env)
    s = load(qtbot, make(env, proxy))
    release = threading.Event()

    def hold_page_two(body):
        if body["page"] == 2:
            release.wait(8)
        return body
    proxy.override[LIST] = hold_page_two
    try:
        s.next_button.click()
        qtbot.waitUntil(lambda: proxy.count(LIST) == 2, timeout=8000)
        pick(s.status_combo, "Cancelled")
        s.apply_filters()
        qtbot.waitUntil(lambda: column(s, 0) == ["P007"], timeout=8000)
        assert runner.pending == 1 and not release.is_set()
        release.set()
        qtbot.waitUntil(lambda: runner.pending == 0, timeout=8000)
        assert column(s, 0) == ["P007"] and s.page == 1 and s.total == 1
    finally:
        release.set()


# ======================================================================== the detail panel
def test_selecting_an_order_shows_its_details_from_one_read_only_call(qtbot, env, make):
    s = load(qtbot, make(env))
    s.table.selectRow(DEFAULT.index("P003"))
    qtbot.waitUntil(lambda: s.detail is not None and s.detail.id == 3, timeout=8000)
    assert s.proxy.count("/purchases/3") == 1 and s.detail_title.text() == "Order P003"
    v = {k: lab.text() for k, lab in s.detail_values.items()}
    assert v["Supplier"] == "Beta GmbH" and v["Responsible buyer"] == "Buyer Ben" and v["Status"] == "Purchase Order"
    assert v["Order date (IST)"] == "2026-11-01" and v["Expected date (IST)"] == "2026-11-14" and v["Amount"] == "EUR 300.00"
    assert v["Days since expected date"].startswith("30 (calculated; receipt status is not known)")
    assert v["Open order"] == "Yes" and v["Record number"] == "3" and set(s.proxy.methods) == {"GET"}


def test_an_order_without_expected_date_or_buyer_says_so_and_shows_dashes(qtbot, env, make):
    s = load(qtbot, make(env))
    s.select_order(5)
    qtbot.waitUntil(lambda: s.detail is not None and s.detail.id == 5, timeout=8000)
    v = {k: lab.text() for k, lab in s.detail_values.items()}
    assert v["Supplier"] == "No supplier" and v["Expected date (IST)"] == os_.DASH and v["Days since expected date"] == os_.DASH
    s.select_order(4)
    qtbot.waitUntil(lambda: s.detail is not None and s.detail.id == 4, timeout=8000)
    assert {k: lab.text() for k, lab in s.detail_values.items()}["Responsible buyer"] == "Not assigned"


def test_the_open_button_opens_only_the_validated_link(qtbot, env, make):
    s = load(qtbot, make(env))
    s.select_order(4)
    qtbot.waitUntil(lambda: s.detail is not None and s.detail.id == 4, timeout=8000)
    assert s.open_button.isEnabled() and s.open_selected() is True
    assert s.opened == ["https://odoo.example.test/web#id=4&model=purchase.order&view_type=form"]


def test_without_a_configured_web_address_the_open_button_is_disabled(qtbot, fast_hasher, make):
    e = PurchaseEnv(rows=ROWS, web_base=None)
    try:
        s = load(qtbot, make(e))
        s.select_order(4)
        qtbot.waitUntil(lambda: s.detail is not None and s.detail.id == 4, timeout=8000)
        assert not s.open_button.isEnabled() and s.open_selected() is False and s.opened == []
    finally:
        e.engine.dispose()


def test_a_slow_answer_for_a_previous_order_cannot_overwrite_the_new_selection(qtbot, env, make, runner):
    proxy = Proxy(env)
    s = load(qtbot, make(env, proxy))
    gate = proxy.gate["/purchases/3"] = threading.Event()
    try:
        s.select_order(3)
        qtbot.waitUntil(lambda: proxy.count("/purchases/3") == 1, timeout=8000)
        s.select_order(4)
        qtbot.waitUntil(lambda: s.detail is not None and s.detail.id == 4, timeout=8000)
        assert runner.pending == 1
        gate.set()
        qtbot.waitUntil(lambda: runner.pending == 0, timeout=8000)
        assert s.detail.id == 4 and s.detail_title.text() == "Order P004"
    finally:
        gate.set()


def test_a_failed_detail_request_shows_an_error_and_keeps_the_list(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override["/purchases/4"] = 500
    s = load(qtbot, make(env, proxy))
    s.select_order(4)
    qtbot.waitUntil(lambda: s.detail_message.isVisible(), timeout=8000)
    assert "Error:" in s.detail_message.text() and s.detail is None and not s.open_button.isVisible() and s.table.rowCount() == 14


def test_the_selection_survives_a_reload_of_the_list(qtbot, env, make):
    s = load(qtbot, make(env))
    s.select_order(3)
    qtbot.waitUntil(lambda: s.detail is not None and s.detail.id == 3, timeout=8000)
    s.apply_filters()
    qtbot.waitUntil(lambda: s.proxy.count(LIST) == 2, timeout=8000)
    qtbot.waitUntil(lambda: not s.loading_state.isVisible(), timeout=8000)
    assert s.table.selectionModel().selectedRows()[0].row() == DEFAULT.index("P003")


# ======================================================================== errors, session, incomplete
def test_a_failed_list_request_shows_an_error_and_no_rows(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[LIST] = 500
    s = make(env, proxy)
    s.ensure_loaded()
    qtbot.waitUntil(lambda: s.list_message.isVisible(), timeout=8000)
    assert "Error:" in s.list_message.text() and s.table.rowCount() == 0 and s.page_label.text() == os_.DASH
    qtbot.waitUntil(lambda: s.refresh_button.isEnabled(), timeout=8000)
    proxy.override.pop(LIST)
    s.refresh_button.click()
    qtbot.waitUntil(lambda: s.table.rowCount() == 14 and not s.list_message.isVisible(), timeout=8000)


def test_failed_options_do_not_stop_the_list(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[OPTIONS] = 500
    s = load(qtbot, make(env, proxy))
    qtbot.waitUntil(lambda: s.refresh_button.isEnabled(), timeout=8000)
    assert s.table.rowCount() == 14 and s.supplier_combo.count() == 1 and not s.list_message.isVisible()


def test_an_unexpected_list_response_is_an_error_not_guessed_data(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[LIST] = lambda body: {**body, "items": [{"id": "x"}]}
    s = make(env, proxy)
    s.ensure_loaded()
    qtbot.waitUntil(lambda: s.list_message.isVisible(), timeout=8000)
    assert s.table.rowCount() == 0


@pytest.mark.parametrize("path", [LIST, "/purchases/4"])
def test_an_ended_session_is_reported_to_the_window(qtbot, env, make, path):
    proxy = Proxy(env)
    s = make(env, proxy)
    if path == LIST:
        proxy.override[LIST] = 401
        with qtbot.waitSignal(s.session_expired, timeout=8000):
            s.ensure_loaded()
        assert not s.list_message.isVisible()
    else:
        load(qtbot, s)
        proxy.override[path] = 401
        with qtbot.waitSignal(s.session_expired, timeout=8000):
            s.select_order(4)
        assert not s.detail_message.isVisible()


def test_a_truncated_cache_is_flagged(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[LIST] = lambda body: {**body, "truncated": True, "record_limit": 10}
    s = load(qtbot, make(env, proxy))
    assert banner_kinds(s) == ["partial"] and "10" in s.banners.itemAt(0).widget().text_label.text()


def test_without_a_service_the_section_is_empty_and_says_so(qtbot):
    s = OrdersSection(theme.LIGHT)
    qtbot.addWidget(s)
    assert not s.connected and s.status_label.text() == os_.NOT_CONNECTED_TEXT and not s.refresh_button.isEnabled()
    s.ensure_loaded()
    s.reload()
    s.apply_filters()
    s.select_order(4)
    assert s.requests_started == 0 and s.table.rowCount() == 0


# ======================================================================== client validation, read-only, source rules
def test_the_client_refuses_unknown_sort_values(env):
    api = ApiClient(BASE, http_client=Proxy(env).http())
    api._set_token("synthetic-test-token")
    for kwargs in ({"sort": "amount_total"}, {"sort": "id; drop"}, {"direction": "up"}):
        with pytest.raises(RejectedRequest):
            api.list_purchases(**kwargs)
    for bad in (0, -1, True, "3", 3_000_000_000):
        with pytest.raises(RejectedRequest):
            api.get_purchase(bad)


def test_only_get_requests_are_made(qtbot, env, make):
    s = load(qtbot, make(env))
    s.select_order(3)
    qtbot.waitUntil(lambda: s.detail is not None, timeout=8000)
    s.refresh_button.click()
    qtbot.waitUntil(lambda: not s.loading, timeout=8000)
    assert set(s.proxy.methods) == {"GET"}


def test_the_module_has_no_forbidden_constructs_and_no_hardcoded_colours():
    src = (ROOT / "desktop/ui/orders_section.py").read_text()
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b", src)
    for banned in ("httpx", "sqlite", "psycopg", "os.environ", "subprocess", "QSettings", "logging", "xmlrpc", "from app"):
        assert banned not in src, banned


def test_the_days_helper_boundaries():
    class Row:
        def __init__(self, group="confirmed", is_open=True, expected="2026-12-13T08:00:00Z"):
            self.group, self.is_open, self.expected_arrival = group, is_open, expected
    t = date(2026, 12, 14)
    assert os_.days_since_expected(Row(), t) == 1
    assert os_.days_since_expected(Row(expected="2026-12-13T18:30:00Z"), t) is None            # 00:00 on the 14th in Kolkata = today
    assert os_.days_since_expected(Row(expected="2026-12-13T18:29:59Z"), t) == 1
    assert os_.days_since_expected(Row(expected="2027-01-01T08:00:00Z"), t) is None
    assert os_.days_since_expected(Row(expected=None), t) is None and os_.days_since_expected(Row(expected="junk"), t) is None
    assert os_.days_since_expected(Row(group="draft"), t) is None and os_.days_since_expected(Row(is_open=False), t) is None


# ======================================================================== themes and the page
@THEMES
def test_both_themes_render_with_tokens_only(qtbot, env, make, name):
    s = load(qtbot, make(env, name=name))
    t = theme.get_tokens(name)
    assert t["text_secondary"] in s.status_label.styleSheet() and t["overdue"] in s.list_message.styleSheet()
    s.select_order(3)
    qtbot.waitUntil(lambda: s.detail is not None, timeout=8000)
    assert s.grab().toImage().width() > 0


def test_switching_theme_restyles_in_place_without_a_request(qtbot, env, make):
    s = load(qtbot, make(env, name="light"))
    s.select_order(3)
    qtbot.waitUntil(lambda: s.detail is not None, timeout=8000)
    before, rows = len(s.proxy.requests), column(s, 0)
    apply_theme_tree(s, theme.DARK)
    assert theme.DARK["text_secondary"] in s.status_label.styleSheet() and len(s.proxy.requests) == before and column(s, 0) == rows


def test_the_page_loads_the_orders_section_lazily_once(qtbot, runner, env):
    proxy = Proxy(env)
    api = ApiClient(BASE, http_client=proxy.http())
    api._set_token("synthetic-test-token")
    page = PurchaseAnalyticsPage(theme.get_tokens("light"), api, runner)
    qtbot.addWidget(page)
    page.show()
    assert proxy.requests == [] and page.orders.requests_started == 0
    page.show_section("orders")
    qtbot.waitUntil(lambda: page.orders.loaded and not page.orders.loading and page.orders.table.rowCount() == 14, timeout=8000)
    assert proxy.count(LIST) == 1 and proxy.count(OPTIONS) == 1 and page.attention.requests_started == 0
    page.show_section("attention")
    page.show_section("orders")
    page.ensure_loaded()
    qtbot.wait(100)
    assert proxy.count(LIST) == 1
    with qtbot.waitSignal(page.session_expired, timeout=8000):
        proxy.override[LIST] = 401
        page.orders.refresh_button.click()
    page.invalidate()
    assert not page.orders.loading
