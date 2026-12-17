"""Stage 7B.2 desktop tests: the Supplier analysis section. Offscreen Qt. The backend is the REAL FastAPI app on in-memory SQLite with
synthetic orders, reached through an in-process proxy (no Odoo, no network, no PostgreSQL).

Synthetic data (tests/test_purchase_intelligence.py), open orders only: Beta GmbH (id 11) 6 open orders, all EUR (200+300+30+40+41+42 =
653.00); Alpha Ltd (id 10) 4 open orders, all USD (100+50.50+20+7 = 177.50); no supplier: 2 open orders, one USD 10.00 and one with an
unknown currency 5.00. Business "today" in the test clock is 2026-12-14."""
import re
import threading
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from desktop.api import intelligence_models as im
from desktop.api.client import ApiClient
from desktop.ui import supplier_section as ss, theme
from desktop.ui.purchase_analytics_page import PurchaseAnalyticsPage
from desktop.ui.supplier_section import SupplierSection
from desktop.ui.widgets import apply_theme_tree
from desktop.workers import TaskRunner
from tests.auth_support import fast_hasher  # noqa: F401
from tests.desktop.conftest import BASE
from tests.desktop.intelligence_support import INTEL, Proxy, meta_patch
from tests.purchase_support import PurchaseEnv
from tests.test_purchase_intelligence import ROWS

ROOT = Path(__file__).resolve().parents[2]
SUPPLIERS, ORDERS = INTEL + "/suppliers", "/purchases"
THEMES = pytest.mark.parametrize("name", theme.THEME_NAMES)
BETA_ORDERS = ["P011", "P010", "P002", "P009", "P003", "P012"]       # open, newest order date first (a missing date last), then highest id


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
    def factory(env, proxy=None, name="light", width=1100):
        proxy = proxy or Proxy(env)
        api = ApiClient(BASE, http_client=proxy.http())
        api._set_token("synthetic-test-token")
        s = SupplierSection(theme.get_tokens(name), api, runner)
        qtbot.addWidget(s)
        s.resize(width, 1200)
        s.show()
        s.proxy = proxy
        return s
    return factory


def settled(qtbot, s):
    qtbot.waitUntil(lambda: s.loaded and not s.loading, timeout=8000)
    return s


def load(qtbot, s):
    s.ensure_loaded()
    return settled(qtbot, s)


def column(table, c):
    return [table.item(r, c).text() for r in range(table.rowCount())]


def banner_kinds(s):
    return [s.banners.itemAt(i).widget().kind for i in range(s.banners.count())]


def inspect(qtbot, s, supplier_id):
    s.select_supplier(supplier_id)
    qtbot.waitUntil(lambda: s.orders_title.isVisible() and not s.orders_loading.isVisible(), timeout=8000)
    return s


def all_text(s):
    return "\n".join([l.text() for l in s.findChildren(QLabel)] +
                     [s.table.item(r, c).text() for r in range(s.table.rowCount()) for c in range(s.table.columnCount())] +
                     [s.orders_table.item(r, c).text() for r in range(s.orders_table.rowCount()) for c in range(s.orders_table.columnCount())])


# ======================================================================== texts and helpers
def test_the_notes_say_what_the_section_covers_and_what_it_does_not_know():
    assert "open purchase orders only" in ss.OPEN_ONLY_NOTE and "not done or cancelled" in ss.OPEN_ONLY_NOTE
    assert "not total or historical supplier spend" in ss.OPEN_ONLY_NOTE
    assert "Receipt status is unknown" in ss.RECEIPT_NOTE and "not labelled late or undelivered" in ss.RECEIPT_NOTE
    assert "may already have been delivered" in ss.RECEIPT_NOTE
    assert "not a risk score" in ss.RANK_NOTE and "performance" in ss.RANK_NOTE and "need not add up" in ss.RANK_NOTE
    assert "current page only" in ss.CHART_TITLE.lower() and "not all suppliers" in ss.CHART_NOTE
    assert ss.PAGE_SIZE == 25 and ss.ORDERS_PAGE_SIZE == 25


def test_money_helpers_never_add_currencies_and_keep_missing_amounts_separate():
    assert [ss.format_amount(v) for v in ("1234.5", "0", "-3.10", "1000000.00")] == ["1,234.50", "0.00", "-3.10", "1,000,000.00"]
    assert [ss.format_amount(v) for v in (None, "", "abc", "NaN", "Infinity", 5, 5.5)] == [ss.DASH] * 7
    m = im.Money(2, "USD", 3, "150.50", 0)
    assert ss.currency_line(m) == "USD 150.50 (3 order(s))"
    assert ss.currency_line(im.Money(2, "USD", 3, "150.50", 2)) == "USD 150.50 (3 order(s)); 2 order(s) without an amount, not in the total"
    assert ss.currency_line(im.Money(2, "USD", 0, "0.00", 2)) == "USD: no amount recorded; 2 order(s) without an amount, not in the total"
    assert ss.currency_line(im.Money(None, "", 1, "5.00", 0)) == "Unknown currency 5.00 (1 order(s))"


def test_amount_text_for_an_order():
    class Row:
        def __init__(self, amount, currency):
            self.amount_total, self.currency = amount, currency
    assert ss.amount_text(Row("200.00", "EUR")) == "EUR 200.00" and ss.amount_text(Row(None, "EUR")) == "No amount"
    assert ss.amount_text(Row("5.00", None)) == "5.00 (no currency recorded)"


# ======================================================================== no service
def test_without_a_service_nothing_is_loaded_invented_or_requested(qtbot):
    s = SupplierSection(theme.get_tokens("light"))
    qtbot.addWidget(s)
    s.show()
    s.ensure_loaded()
    s.reload()
    s.select_supplier(11)
    assert not s.connected and s.status_label.text() == "This section is not connected to the service." and not s.refresh_button.isEnabled()
    assert s.requests_started == 0 and s.table.rowCount() == 0 and s.chart.data() == [] and not s.inspect_button.isEnabled()
    assert all(c.value_label.text() == "—" for c in s.cards.values())
    assert s.orders_empty.isVisible() and s.orders_empty.title_label.text() == "No supplier selected"


# ======================================================================== ranking
def test_the_ranking_table_kpis_and_exactly_one_get_request(qtbot, env, make):
    s = load(qtbot, make(env))
    assert s.proxy.requests == [(SUPPLIERS, {"page": "1", "page_size": "25"})] and set(s.proxy.methods) == {"GET"}
    assert [c.value_label.text() for c in s.cards.values()] == ["2", "12", "2"]
    assert [c.title_label.text() for c in s.cards.values()] == ["Suppliers with open orders", "Open purchase orders", "Open orders without a supplier"]
    assert column(s.table, 0) == ["1", "2", "3"] and column(s.table, 1) == ["Beta GmbH", "Alpha Ltd", "No supplier recorded"]
    assert column(s.table, 2) == ["6", "4", "2"]
    assert column(s.table, 3) == ["2", "3", "2"] and column(s.table, 4) == ["1", "1", "0"] and column(s.table, 5) == ["3", "0", "0"]
    assert column(s.table, 6) == ["1", "2", "1"]
    assert [s.table.horizontalHeaderItem(c).text() for c in range(s.table.columnCount())] == list(ss.RANK_HEADERS)
    assert s.page_label.text() == "Page 1 of 1  |  3 supplier row(s)" and not s.prev_button.isEnabled() and not s.next_button.isEnabled()
    assert s.status_label.text() in ("Never synchronised",) or s.status_label.text().startswith("Cached data as of ")


def test_every_currency_is_kept_separate_and_nothing_is_added_across_currencies(qtbot, env, make):
    s = load(qtbot, make(env))
    assert column(s.table, 7)[0] == "EUR 653.00 (6 order(s))" and column(s.table, 7)[1] == "USD 177.50 (4 order(s))"
    assert column(s.table, 7)[2].split("\n") == ["USD 10.00 (1 order(s))", "Unknown currency 5.00 (1 order(s))"]       # one line per currency
    text = all_text(s)
    for forbidden in ("830.50", "845.50", "835.50", "668.00"):                  # 653+177.5, +15, +5.5, 653+15
        assert forbidden not in text, forbidden
    assert "total spend" not in text.lower().replace("not total or historical supplier spend", "")


def test_missing_amounts_are_counted_separately_and_never_added(qtbot, env, make):
    proxy = Proxy(env)

    def edit(body):
        row = body["items"][0]
        row["currency_totals"] = [{"currency_id": 1, "currency": "EUR", "orders": 4, "total": "653.00", "orders_without_amount": 2},
                                  {"currency_id": 2, "currency": "USD", "orders": 0, "total": "0.00", "orders_without_amount": 1}]
        return body
    proxy.override[SUPPLIERS] = edit
    s = load(qtbot, make(env, proxy))
    assert column(s.table, 7)[0].split("\n") == ["EUR 653.00 (4 order(s)); 2 order(s) without an amount, not in the total",
                                                 "USD: no amount recorded; 1 order(s) without an amount, not in the total"]


def test_the_ranking_is_not_described_as_risk_late_or_performance(qtbot, env, make):
    s = load(qtbot, make(env))
    text = all_text(s).lower().replace(ss.RECEIPT_NOTE.lower(), "")            # the receipt note itself says orders are NOT labelled so
    for banned in ("risk level", "high risk", "overdue", "undelivered", "unreceived", "reliab", "best supplier", "worst supplier",
                   "late deliver", "supplier score"):
        assert banned not in text, banned
    assert all(l.textFormat() == Qt.PlainText for l in s.findChildren(QLabel))


def test_the_chart_shows_the_current_page_only_and_says_so(qtbot, env, make):
    s = load(qtbot, make(env))
    assert s.chart_panel.heading.title_label.text() == ss.CHART_TITLE and "current page only" in ss.CHART_TITLE.lower()
    assert s.chart_panel.heading.subtitle_label.text() == ss.CHART_NOTE
    assert s.chart.data() == [("Beta GmbH", 6, "accent"), ("Alpha Ltd", 4, "accent"), ("No supplier recorded", 2, "neutral")]
    assert not s.chart_message.isVisible()


def test_ranking_pagination_loads_the_requested_page_and_the_chart_follows_the_page(qtbot, env, make, monkeypatch):
    monkeypatch.setattr(ss, "PAGE_SIZE", 2)
    s = load(qtbot, make(env))
    assert s.proxy.params(SUPPLIERS) == [{"page": "1", "page_size": "2"}] and column(s.table, 1) == ["Beta GmbH", "Alpha Ltd"]
    assert s.page_label.text() == "Page 1 of 2  |  3 supplier row(s)" and not s.prev_button.isEnabled() and s.next_button.isEnabled()
    s.next_button.click()
    qtbot.waitUntil(lambda: column(s.table, 1) == ["No supplier recorded"] and not s.loading, timeout=8000)
    assert s.proxy.params(SUPPLIERS)[-1] == {"page": "2", "page_size": "2"} and s.page == 2
    assert column(s.table, 0) == ["3"] and s.chart.data() == [("No supplier recorded", 2, "neutral")]
    assert s.prev_button.isEnabled() and not s.next_button.isEnabled()
    assert [c.value_label.text() for c in s.cards.values()] == ["2", "12", "2"]                    # the KPIs describe all suppliers
    s.prev_button.click()
    qtbot.waitUntil(lambda: column(s.table, 1) == ["Beta GmbH", "Alpha Ltd"] and not s.loading, timeout=8000)
    assert s.page == 1


# ======================================================================== selecting a supplier and inspecting its orders
def test_before_a_supplier_is_selected_no_orders_are_requested(qtbot, env, make):
    s = load(qtbot, make(env))
    assert s.proxy.count(ORDERS) == 0 and s.orders_empty.isVisible() and not s.orders_table.isVisible() and not s.inspect_button.isEnabled()
    assert s.orders_empty.text_label.text() == ss.SELECT_HINT_TEXT and s.orders_page_label.text() == ss.DASH


def test_clicking_a_supplier_lists_its_open_orders_with_the_existing_endpoint(qtbot, env, make):
    s = load(qtbot, make(env))
    s.table.cellClicked.emit(0, 1)
    qtbot.waitUntil(lambda: s.orders_table.rowCount() == 6, timeout=8000)
    assert s.proxy.params(ORDERS) == [{"group": "open", "supplier_id": "11", "page": "1", "page_size": "25", "date_field": "order"}]
    assert set(s.proxy.methods) == {"GET"} and {p for p, _ in s.proxy.requests} == {SUPPLIERS, ORDERS}
    assert s.orders_title.text() == "Open purchase orders of Beta GmbH" and s.orders_title.isVisible()
    assert [s.orders_table.horizontalHeaderItem(c).text() for c in range(6)] == list(ss.ORDER_HEADERS)
    assert column(s.orders_table, 0) == BETA_ORDERS
    assert column(s.orders_table, 5) == ["EUR 41.00", "EUR 40.00", "EUR 200.00", "EUR 30.00", "EUR 300.00", "EUR 42.00"]
    assert column(s.orders_table, 1) == ["2026-12-07", "2026-12-06", "2026-12-01", "2026-11-30", "2026-11-01", ss.DASH]       # IST dates
    assert column(s.orders_table, 2) == [ss.DASH, ss.DASH, "2026-12-14", ss.DASH, "2026-11-14", ss.DASH]                     # 2026-12-13 18:30 UTC
    assert column(s.orders_table, 3) == ["Buyer Ben"] * 6
    served = {r["number"]: r["state_label"] for r in env.get(ORDERS, group="open", supplier_id=11).json()["items"]}
    assert column(s.orders_table, 4) == [served[n] for n in BETA_ORDERS] and all(column(s.orders_table, 4))
    assert s.orders_page_label.text() == "Page 1 of 1  |  6 open order(s)" and not s.orders_note.isVisible() and not s.orders_empty.isVisible()
    assert s.orders_table.isVisible() and not s.orders_message.isVisible()


def test_the_inspected_orders_are_only_open_orders_of_that_supplier(qtbot, env, make):
    s = load(qtbot, make(env))
    inspect(qtbot, s, 10)
    qtbot.waitUntil(lambda: s.orders_table.rowCount() == 4, timeout=8000)
    assert sorted(column(s.orders_table, 0)) == ["P001", "P004", "P008", "P014"]            # P006 (done) and P007 (cancelled) are not open
    assert all(a.startswith("USD ") for a in column(s.orders_table, 5))
    assert s.selected == {"id": 10, "name": "Alpha Ltd", "open_orders": 4}


def test_the_inspect_button_and_the_enter_key_work_for_keyboard_users(qtbot, env, make):
    s = load(qtbot, make(env))
    assert not s.inspect_button.isEnabled()
    s.table.selectRow(1)
    assert s.inspect_button.isEnabled() and s.proxy.count(ORDERS) == 0                        # selecting alone makes no request
    s.inspect_button.click()
    qtbot.waitUntil(lambda: s.orders_table.rowCount() == 4, timeout=8000)
    assert s.proxy.params(ORDERS)[-1]["supplier_id"] == "10"
    s.table.selectRow(0)
    s.table.itemActivated.emit(s.table.item(0, 1))                                          # what the Enter key emits
    qtbot.waitUntil(lambda: s.orders_table.rowCount() == 6, timeout=8000)
    assert s.proxy.params(ORDERS)[-1]["supplier_id"] == "11" and s.selected["name"] == "Beta GmbH"
    assert s.table.focusPolicy() != Qt.NoFocus and s.inspect_button.focusPolicy() != Qt.NoFocus


def test_the_no_supplier_row_is_shown_but_cannot_be_selected_or_inspected(qtbot, env, make):
    s = load(qtbot, make(env))
    assert column(s.table, 1)[2] == ss.NO_SUPPLIER_NAME
    for c in range(s.table.columnCount()):
        flags = s.table.item(2, c).flags()
        assert not flags & Qt.ItemIsSelectable and flags & Qt.ItemIsEnabled and ss.NO_SUPPLIER_HINT == s.table.item(2, c).toolTip()
        assert s.table.item(0, c).flags() & Qt.ItemIsSelectable
    s.table.selectRow(2)
    assert s.table.selectionModel().selectedRows() == [] and not s.inspect_button.isEnabled()
    s.table.cellClicked.emit(2, 1)
    s.table.itemActivated.emit(s.table.item(2, 1))
    s.select_supplier(None)
    qtbot.wait(150)
    assert s.proxy.count(ORDERS) == 0 and s.selected is None
    assert s.rank_hint.isVisible() and s.rank_hint.text() == ss.NO_SUPPLIER_HINT


def test_orders_pagination_and_the_orders_list_stays_when_the_ranking_page_changes(qtbot, env, make, monkeypatch):
    monkeypatch.setattr(ss, "ORDERS_PAGE_SIZE", 4)
    monkeypatch.setattr(ss, "PAGE_SIZE", 2)
    s = load(qtbot, make(env))
    s.select_supplier(11)
    qtbot.waitUntil(lambda: s.orders_table.rowCount() == 4, timeout=8000)
    assert column(s.orders_table, 0) == BETA_ORDERS[:4] and s.orders_page_label.text() == "Page 1 of 2  |  6 open order(s)"
    assert not s.orders_prev.isEnabled() and s.orders_next.isEnabled()
    s.orders_next.click()
    qtbot.waitUntil(lambda: column(s.orders_table, 0) == BETA_ORDERS[4:], timeout=8000)
    assert s.proxy.params(ORDERS)[-1]["page"] == "2" and s.proxy.params(ORDERS)[-1]["page_size"] == "4"
    assert s.orders_prev.isEnabled() and not s.orders_next.isEnabled()
    s.next_button.click()                                                                        # ranking page 2: the orders stay
    qtbot.waitUntil(lambda: column(s.table, 1) == [ss.NO_SUPPLIER_NAME] and not s.loading, timeout=8000)
    assert column(s.orders_table, 0) == BETA_ORDERS[4:] and s.orders_title.text() == "Open purchase orders of Beta GmbH"
    s.prev_button.click()
    qtbot.waitUntil(lambda: column(s.table, 1) == ["Beta GmbH", "Alpha Ltd"] and not s.loading, timeout=8000)
    assert [r for r in s.table.selectionModel().selectedRows()][0].row() == 0                  # the inspected supplier is highlighted again
    s.orders_prev.click()
    qtbot.waitUntil(lambda: column(s.orders_table, 0) == BETA_ORDERS[:4], timeout=8000)


def test_a_different_count_between_ranking_and_list_is_explained(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[ORDERS] = lambda body: {**body, "total": 5, "pages": 1, "items": body["items"][:5]}
    s = load(qtbot, make(env, proxy))
    s.select_supplier(11)
    qtbot.waitUntil(lambda: s.orders_note.isVisible(), timeout=8000)
    note = s.orders_note.text()
    assert "5 open order(s) but the ranking showed 6" in note and "cache may have refreshed between the two requests" in note
    assert s.orders_page_label.text() == "Page 1 of 1  |  5 open order(s)" and s.orders_table.rowCount() == 5


def test_equal_counts_show_no_mismatch_note_and_a_truncated_list_names_the_limit(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[ORDERS] = lambda body: {**body, "truncated": True, "record_limit": 10}
    s = load(qtbot, make(env, proxy))
    s.select_supplier(11)
    qtbot.waitUntil(lambda: s.orders_table.rowCount() == 6, timeout=8000)
    assert s.orders_note.isVisible() and "(10)" in s.orders_note.text() and "refreshed" not in s.orders_note.text()
    del proxy.override[ORDERS]
    s.select_supplier(11)
    qtbot.waitUntil(lambda: not s.orders_note.isVisible() and s.orders_table.rowCount() == 6, timeout=8000)


def test_an_empty_orders_list_has_its_own_empty_state(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[ORDERS] = lambda body: {**body, "items": [], "total": 0, "pages": 0}
    s = load(qtbot, make(env, proxy))
    s.select_supplier(11)
    qtbot.waitUntil(lambda: s.orders_empty.isVisible(), timeout=8000)
    assert s.orders_empty.title_label.text() == "No open purchase orders" and "cached data" in s.orders_empty.text_label.text()
    assert not s.orders_table.isVisible() and s.orders_page_label.text() == "Page 1 of 1  |  0 open order(s)"
    assert "5" not in s.orders_note.text() and "0 open order(s) but the ranking showed 6" in s.orders_note.text()


def test_an_orders_error_is_shown_in_its_panel_only_and_a_retry_recovers(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[ORDERS] = 500
    s = load(qtbot, make(env, proxy))
    s.select_supplier(11)
    qtbot.waitUntil(lambda: s.orders_message.isVisible(), timeout=8000)
    assert s.orders_message.text().startswith("Error: ") and "Refresh" in s.orders_message.text()
    assert not s.orders_table.isVisible() and s.orders_table.rowCount() == 0 and s.orders_page_label.text() == ss.DASH
    assert s.table.rowCount() == 3 and not s.rank_message.isVisible()                          # the ranking is untouched
    del proxy.override[ORDERS]
    s.refresh_button.click()                                                                    # reloads the ranking and the selected supplier
    qtbot.waitUntil(lambda: s.orders_table.rowCount() == 6 and not s.loading, timeout=8000)
    assert not s.orders_message.isVisible() and s.orders_table.isVisible()


# ======================================================================== loading, empty, error, session, stale, incomplete
def test_loading_state_runs_only_while_loading(qtbot, env, make):
    proxy = Proxy(env)
    gate = proxy.gate[SUPPLIERS] = threading.Event()
    s = make(env, proxy)
    s.ensure_loaded()
    assert s.loading and not s.refresh_button.isEnabled() and s.loading_state.isVisible() and s.loading_state.is_running
    assert not s.prev_button.isEnabled() and not s.next_button.isEnabled() and s.status_label.text() == "Loading…"
    gate.set()
    settled(qtbot, s)
    assert not s.loading_state.is_running and not s.loading_state.isVisible() and s.refresh_button.isEnabled()


def test_an_empty_cache_shows_an_empty_state_and_true_zeros(qtbot, runner, fast_hasher):
    e = PurchaseEnv(rows=[])
    try:
        proxy = Proxy(e)
        api = ApiClient(BASE, http_client=proxy.http())
        api._set_token("synthetic-test-token")
        s = SupplierSection(theme.get_tokens("light"), api, runner)
        qtbot.addWidget(s)
        s.show()
        load(qtbot, s)
        assert s.table.rowCount() == 0 and not s.table.isVisible() and s.rank_empty.isVisible()
        assert s.rank_empty.title_label.text() == "No open purchase orders" and "cached data" in s.rank_empty.text_label.text()
        assert [c.value_label.text() for c in s.cards.values()] == ["0", "0", "0"] and s.chart.data() == [] and not s.chart.isVisible()
        assert s.chart_message.isVisible() and s.page_label.text() == "Page 1 of 1  |  0 supplier row(s)"
    finally:
        e.engine.dispose()


def test_a_ranking_error_shows_a_message_no_old_figures_and_refresh_recovers(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[SUPPLIERS] = 500
    s = load(qtbot, make(env, proxy))
    assert s.rank_message.isVisible() and s.rank_message.text().startswith("Error: ") and "Refresh" in s.rank_message.text()
    assert s.chart_message.isVisible() and s.chart.data() == [] and not s.chart.isVisible()
    assert s.table.rowCount() == 0 and not s.table.isVisible() and s.status_label.text().startswith("Error: ")
    assert all(c.value_label.text() == "—" and c.supporting_label.text() == "Could not be loaded" for c in s.cards.values())
    assert s.page_label.text() == ss.DASH and s.refresh_button.isEnabled() and not s.loading_state.isVisible()
    del proxy.override[SUPPLIERS]
    s.refresh_button.click()
    qtbot.waitUntil(lambda: s.table.rowCount() == 3 and not s.loading, timeout=8000)
    assert not s.rank_message.isVisible() and not s.chart_message.isVisible() and s.chart.isVisible()


def test_an_unexpected_response_is_an_error_not_guessed_data(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[SUPPLIERS] = lambda body: {**body, "items": [{"rank": "first"}]}
    s = load(qtbot, make(env, proxy))
    assert s.rank_message.isVisible() and s.table.rowCount() == 0 and s.chart.data() == []


@pytest.mark.parametrize("path", [SUPPLIERS, ORDERS])
def test_an_ended_session_is_reported_to_the_window(qtbot, env, make, path):
    proxy = Proxy(env)
    proxy.override[path] = 401
    s = make(env, proxy)
    with qtbot.waitSignal(s.session_expired, timeout=8000):
        if path == SUPPLIERS:
            s.ensure_loaded()
        else:
            proxy.override.pop(path)
            load(qtbot, s)
            proxy.override[path] = 401
            s.select_supplier(11)
    qtbot.waitUntil(lambda: not s.loading and not s.orders_loading.isVisible(), timeout=8000)
    assert s.refresh_button.isEnabled() and not s.orders_message.isVisible()
    assert not s.rank_message.isVisible()                                                          # an ended session is not an ordinary error


def test_the_status_line_and_banners_for_a_never_synchronised_cache(qtbot, env, make):
    s = load(qtbot, make(env))                            # the fixture has no successful synchronisation
    assert banner_kinds(s) == ["partial"] and "never synced" in s.banners.itemAt(0).widget().text_label.text()


def test_stale_cache_banner(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[SUPPLIERS] = meta_patch(cache={"stale": True, "state": "stale", "stale_reason": "database unavailable"}, complete=False,
                                           incomplete_reasons=["stale_cache_database_unavailable"])
    s = load(qtbot, make(env, proxy))
    assert banner_kinds(s) == ["stale"] and "older cached copy" in s.banners.itemAt(0).widget().text_label.text()
    assert s.table.rowCount() == 3 and s.status_label.text() != ""


def test_truncated_data_banner_names_the_record_limit_and_a_refresh_clears_banners(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[SUPPLIERS] = meta_patch(truncated=True, record_limit=10, complete=False, incomplete_reasons=["record_limit_reached"])
    s = load(qtbot, make(env, proxy))
    assert banner_kinds(s) == ["partial"] and "(10)" in s.banners.itemAt(0).widget().text_label.text()
    del proxy.override[SUPPLIERS]
    s.refresh_button.click()
    qtbot.waitUntil(lambda: not s.loading and banner_kinds(s) == ["partial"] and "never synced" in s.banners.itemAt(0).widget().text_label.text(),
                    timeout=8000)


# ======================================================================== generation guards
def test_old_ranking_answers_never_replace_newer_ones(qtbot, env, make, monkeypatch):
    monkeypatch.setattr(ss, "PAGE_SIZE", 2)
    s = load(qtbot, make(env))
    old = im.parse_suppliers(env.client.get(SUPPLIERS, params={"page": 1, "page_size": 2}, headers=s.proxy.headers).json())
    old_generation = s._rank_generation
    s.next_button.click()
    qtbot.waitUntil(lambda: column(s.table, 1) == [ss.NO_SUPPLIER_NAME] and not s.loading, timeout=8000)
    s._ranking_ok(old_generation, old)                                                         # an answer to an older request arrives late
    s._ranking_failed(old_generation, RuntimeError("late"))
    assert column(s.table, 1) == [ss.NO_SUPPLIER_NAME] and not s.rank_message.isVisible() and s.page == 2
    s.invalidate()
    s._ranking_ok(s._rank_generation - 1, old)
    assert column(s.table, 1) == [ss.NO_SUPPLIER_NAME]


def test_old_orders_answers_never_replace_newer_ones(qtbot, env, make):
    s = load(qtbot, make(env))
    s.select_supplier(11)
    qtbot.waitUntil(lambda: s.orders_table.rowCount() == 6, timeout=8000)
    from desktop.api import purchase_models as pm
    beta = pm.parse_listing(env.client.get(ORDERS, params={"group": "open", "supplier_id": 11}, headers=s.proxy.headers).json())
    old_generation = s._orders_generation
    s.select_supplier(10)
    qtbot.waitUntil(lambda: s.orders_table.rowCount() == 4, timeout=8000)
    s._orders_ok(old_generation, beta)                                                         # the answer for the supplier chosen before
    s._orders_failed(old_generation, RuntimeError("late"))
    assert s.orders_table.rowCount() == 4 and s.orders_title.text() == "Open purchase orders of Alpha Ltd" and not s.orders_message.isVisible()
    s.invalidate()
    s._orders_ok(s._orders_generation - 1, beta)
    assert s.orders_table.rowCount() == 4


def test_invalidate_discards_in_flight_answers(qtbot, env, make):
    proxy = Proxy(env)
    gate = proxy.gate[SUPPLIERS] = threading.Event()
    s = make(env, proxy)
    s.ensure_loaded()
    s.invalidate()
    gate.set()
    qtbot.wait(300)
    assert s.table.rowCount() == 0 and all(c.value_label.text() == "—" for c in s.cards.values()) and not s.loading


def test_a_slow_orders_answer_for_a_previous_selection_is_ignored(qtbot, env, make):
    proxy = Proxy(env)
    s = load(qtbot, make(env, proxy))
    gate = proxy.gate[ORDERS] = threading.Event()
    s.select_supplier(11)                                  # request 1 waits at the gate
    qtbot.waitUntil(lambda: s.proxy.count(ORDERS) == 1, timeout=8000)
    first = s._orders_generation
    del proxy.gate[ORDERS]
    s.select_supplier(10)                                  # request 2 is answered at once
    qtbot.waitUntil(lambda: s.orders_table.rowCount() == 4, timeout=8000)
    assert s._orders_generation == first + 1
    gate.set()                                             # request 1 is answered now, too late
    qtbot.wait(300)
    assert s.orders_table.rowCount() == 4 and s.orders_title.text() == "Open purchase orders of Alpha Ltd"


# ======================================================================== read-only behaviour
def test_a_whole_session_of_use_sends_only_get_requests_to_the_two_approved_endpoints(qtbot, env, make, monkeypatch):
    monkeypatch.setattr(ss, "PAGE_SIZE", 2)
    s = load(qtbot, make(env))
    s.select_supplier(11)
    qtbot.waitUntil(lambda: s.orders_table.rowCount() == 6, timeout=8000)
    s.next_button.click()
    qtbot.waitUntil(lambda: s.page == 2 and not s.loading, timeout=8000)
    s.refresh_button.click()
    qtbot.waitUntil(lambda: not s.loading and s.orders_table.rowCount() == 6, timeout=8000)
    apply_theme_tree(s, theme.DARK)
    assert set(s.proxy.methods) == {"GET"} and {p for p, _ in s.proxy.requests} == {SUPPLIERS, ORDERS}
    assert s.proxy.params(ORDERS) and all(q["group"] == "open" and q["supplier_id"] == "11" for q in s.proxy.params(ORDERS))
    assert set(re.findall(r"self\._api\.(\w+)", (ROOT / "desktop/ui/supplier_section.py").read_text())) == {"list_intelligence_suppliers",
                                                                                                          "list_purchases"}


def test_the_module_has_no_forbidden_constructs_and_no_hardcoded_colours():
    src = (ROOT / "desktop/ui/supplier_section.py").read_text()
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b", src)
    for banned in ("httpx", "sqlite", "psycopg", "os.environ", "subprocess", "QSettings", "logging", "xmlrpc", "from app"):
        assert banned not in src, banned


# ======================================================================== themes and layout
@THEMES
def test_both_themes_render_the_section_with_tokens_only(qtbot, env, make, name):
    s = load(qtbot, make(env, name=name))
    t = theme.get_tokens(name)
    assert s.chart.tokens is t and t["surface"] in s.chart_panel.styleSheet() and t["text_secondary"] in s.status_label.styleSheet()
    assert t["overdue"] in s.rank_message.styleSheet()
    s.table.selectRow(0)
    assert s.grab().toImage().width() > 0 and s.table.selectionModel().selectedRows()


def test_switching_theme_restyles_the_section_in_place_without_a_request(qtbot, env, make):
    s = load(qtbot, make(env, name="light"))
    s.select_supplier(11)
    qtbot.waitUntil(lambda: s.orders_table.rowCount() == 6, timeout=8000)
    before = len(s.proxy.requests)
    rows_before = (column(s.table, 1), column(s.orders_table, 0), s.chart.data())
    apply_theme_tree(s, theme.DARK)
    assert s.chart.tokens is theme.DARK and theme.DARK["surface"] in s.chart_panel.styleSheet()
    assert theme.DARK["text_secondary"] in s.status_label.styleSheet() and theme.DARK["text"] in s.orders_title.styleSheet()
    assert (column(s.table, 1), column(s.orders_table, 0), s.chart.data()) == rows_before and len(s.proxy.requests) == before
    apply_theme_tree(s, theme.LIGHT)
    assert theme.LIGHT["surface"] in s.chart_panel.styleSheet()


@pytest.mark.parametrize("width", [700, 900, 1100, 1480, 1920])
def test_the_section_inside_the_page_never_scrolls_horizontally_and_stays_in_the_viewport(qtbot, runner, env, width):
    proxy = Proxy(env)
    api = ApiClient(BASE, http_client=proxy.http())
    api._set_token("synthetic-test-token")
    page = PurchaseAnalyticsPage(theme.get_tokens("light"), api, runner)
    qtbot.addWidget(page)
    page.resize(width, 900)
    page.show()
    page.show_section("suppliers")
    qtbot.waitUntil(lambda: page.suppliers.loaded and not page.suppliers.loading, timeout=8000)
    page.suppliers.select_supplier(11)
    qtbot.waitUntil(lambda: page.suppliers.orders_table.rowCount() == 6, timeout=8000)
    qtbot.wait(50)
    assert not page.horizontalScrollBar().isVisible() and page.horizontalScrollBar().maximum() == 0
    vp = page.viewport()
    for w in (page.suppliers.chart_panel, page.suppliers.ranking_panel, page.suppliers.orders_panel, page.suppliers.kpi_grid):
        left, right = w.mapTo(vp, w.rect().topLeft()).x(), w.mapTo(vp, w.rect().topRight()).x()
        assert left >= 0 and right <= vp.width(), (w, left, right, vp.width())
    assert page.content.width() <= 1480 and all(c.geometry().width() > 0 for c in page.suppliers.cards.values())


# ======================================================================== inside the page
def test_the_page_loads_the_supplier_section_lazily_once_and_only_when_it_is_shown(qtbot, runner, env):
    proxy = Proxy(env)
    api = ApiClient(BASE, http_client=proxy.http())
    api._set_token("synthetic-test-token")
    page = PurchaseAnalyticsPage(theme.get_tokens("light"), api, runner)
    qtbot.addWidget(page)
    page.show()
    assert proxy.requests == [] and page.suppliers.requests_started == 0
    page.show_section("suppliers")
    qtbot.waitUntil(lambda: page.suppliers.loaded and not page.suppliers.loading, timeout=8000)
    assert proxy.count(SUPPLIERS) == 1 and page.suppliers.table.rowCount() == 3 and page.attention.requests_started == 0
    page.show_section("attention")
    page.show_section("suppliers")
    page.ensure_loaded()
    qtbot.wait(100)
    assert proxy.count(SUPPLIERS) == 1                                                        # coming back never reloads
    with qtbot.waitSignal(page.session_expired, timeout=8000):
        proxy.override[SUPPLIERS] = 401
        page.suppliers.refresh_button.click()
    page.invalidate()
    assert not page.suppliers.loading
