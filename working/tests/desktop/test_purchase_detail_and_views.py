"""Stage 7C desktop tests: clickable PO numbers and the detail window, the schedule and order-age views, and the receipt tracking
statement. Offscreen Qt. The backend is the REAL FastAPI app on in-memory SQLite with synthetic orders (no Odoo, no network, no
PostgreSQL). The business "today" is fixed at 2026-12-14."""
import re
import threading
from datetime import date
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from desktop.api.client import ApiClient
from desktop.api.errors import RejectedRequest
from desktop.ui import orders_section as os_, purchase_detail as pd, receipt_section as rs, theme
from desktop.ui.attention_section import AttentionSection
from desktop.ui.follow_up_section import FollowUpSection
from desktop.ui.orders_section import OrdersSection
from desktop.ui.purchase_analytics_page import PurchaseAnalyticsPage
from desktop.ui.receipt_section import ReceiptSection
from desktop.ui.supplier_section import SupplierSection
from desktop.workers import TaskRunner
from tests.auth_support import fast_hasher  # noqa: F401
from tests.desktop.conftest import BASE
from tests.desktop.intelligence_support import INTEL, Proxy
from tests.purchase_support import PurchaseEnv
from tests.test_purchase_intelligence import ROWS

ROOT = Path(__file__).resolve().parents[2]
LIST, SUMMARY = "/purchases", "/purchases/summary"
TODAY = date(2026, 12, 14)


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


def api_for(proxy):
    api = ApiClient(BASE, http_client=proxy.http())
    api._set_token("synthetic-test-token")
    return api


def column(table, c):
    return [table.item(r, c).text() for r in range(table.rowCount())]


def wait_dialog(qtbot, section):
    qtbot.waitUntil(lambda: section.detail_dialog is not None and section.detail_dialog.loaded, timeout=8000)
    return section.detail_dialog


# ======================================================================== schedule and age helpers
class Row:
    def __init__(self, group="confirmed", is_open=True, expected="2026-12-20T08:00:00Z", order="2026-12-01T08:00:00Z"):
        self.group, self.is_open, self.expected_arrival, self.order_date = group, is_open, expected, order


@pytest.mark.parametrize("expected, status, short", [
    ("2026-12-13T18:29:59Z", "Scheduled date passed 1 day(s) ago, receipt status unavailable", "Date passed (1 d ago)"),
    ("2026-12-13T18:30:00Z", "Approaching: scheduled for today", "Approaching (today)"),
    ("2026-12-14T18:29:59Z", "Approaching: scheduled for today", "Approaching (today)"),
    ("2026-12-14T18:30:00Z", "Approaching: 1 day(s) remaining", "Approaching (1 d)"),
    ("2026-12-17T08:00:00Z", "Approaching: 3 day(s) remaining", "Approaching (3 d)"),
    ("2026-12-18T08:00:00Z", "Scheduled: 4 day(s) remaining", "Scheduled (4 d)"),
    (None, "No scheduled date", "No scheduled date"),
    ("junk", "No scheduled date", "No scheduled date")])
def test_schedule_status_boundaries(expected, status, short):
    r = Row(expected=expected)
    assert pd.schedule_status(r, TODAY) == status and pd.schedule_short(r, TODAY) == short


def test_only_confirmed_open_orders_have_a_schedule_and_nothing_is_called_late_or_received():
    assert pd.schedule_status(Row(group="draft"), TODAY) == "Not confirmed yet, so no delivery schedule"
    assert pd.schedule_status(Row(group="pending_approval"), TODAY) == "Not confirmed yet, so no delivery schedule"
    assert pd.schedule_status(Row(is_open=False), TODAY) == "Closed order" and pd.schedule_short(Row(is_open=False), TODAY) == "Closed"
    for expected in ("2026-01-01T08:00:00Z", "2026-12-14T08:00:00Z", "2027-01-01T08:00:00Z", None):
        for text in (pd.schedule_status(Row(expected=expected), TODAY), pd.schedule_short(Row(expected=expected), TODAY)):
            low = text.lower()
            assert "late" not in low.split() and "unreceived" not in low and "fully received" not in low and "overdue" not in low


@pytest.mark.parametrize("order, age", [("2026-12-14T08:00:00Z", 0), ("2026-12-11T08:00:00Z", 3), ("2026-12-10T08:00:00Z", 4),
                                        ("2026-11-29T18:29:59Z", 15), ("2026-12-20T08:00:00Z", None), (None, None), ("junk", None)])
def test_order_age_boundaries(order, age):
    assert pd.order_age_days(Row(order=order), TODAY) == age


def test_age_never_changes_the_schedule_status():
    old = Row(order="2026-01-01T08:00:00Z", expected="2026-12-30T08:00:00Z")
    assert pd.order_age_days(old, TODAY) == 347 and pd.schedule_status(old, TODAY) == "Scheduled: 16 day(s) remaining"


# ======================================================================== the detail window
@pytest.fixture
def orders_section(qtbot, env, runner):
    def factory(proxy=None, **kwargs):
        proxy = proxy or Proxy(env)
        opened = []
        s = OrdersSection(theme.get_tokens("light"), api_for(proxy), runner, today_fn=lambda: TODAY,
                          opener=lambda url: opened.append(url) or True, **kwargs)
        qtbot.addWidget(s)
        s.resize(1200, 1400)
        s.show()
        s.proxy, s.opened = proxy, opened
        s.ensure_loaded()
        qtbot.waitUntil(lambda: s.loaded and not s.loading and s.table.rowCount() > 0, timeout=8000)
        return s
    return factory


def test_every_po_number_cell_is_a_link_that_carries_the_record_id(orders_section):
    s = orders_section()
    for r in range(s.table.rowCount()):
        item = s.table.item(r, 0)
        assert item.font().underline() and item.data(Qt.UserRole) == s.rows[r].id and item.toolTip() == pd.PO_HINT
        assert not s.table.item(r, 1).font().underline() and s.table.item(r, 1).data(Qt.UserRole) is None


def test_clicking_a_po_number_opens_the_full_detail_window(qtbot, orders_section):
    s = orders_section()
    row = column(s.table, 0).index("P003")
    s.table.cellClicked.emit(row, 0)
    d = wait_dialog(qtbot, s)
    assert d.isVisible() and d.title_label.text() == "Purchase order P003" and d.row.id == 3
    v = {k: lab.text() for k, lab in d.values.items()}
    assert v["Supplier"] == "Beta GmbH" and v["Responsible buyer"] == "Buyer Ben" and v["Status"] == "Purchase Order"
    assert v["Order date (IST)"] == "2026-11-01" and v["Scheduled / expected date (IST)"] == "2026-11-14" and v["Amount"] == "EUR 300.00"
    assert v["Order age"].startswith("43 day(s)") and "not a delivery delay" in v["Order age"]
    assert v["Schedule status"] == "Scheduled date passed 30 day(s) ago, receipt status unavailable"
    assert v["Open order"] == "Yes" and v["Record number"] == "3"
    paths = [p for p, _ in s.proxy.requests]
    assert paths.count(SUMMARY) == 1 and paths.count("/purchases/3") == 1 and set(s.proxy.methods) == {"GET"}


def test_a_click_outside_the_number_column_opens_nothing(orders_section):
    s = orders_section()
    s.table.cellClicked.emit(0, 1)
    assert getattr(s, "detail_dialog", None) is None


def test_the_window_names_what_the_approved_data_does_not_hold(qtbot, orders_section):
    s = orders_section()
    s.table.cellClicked.emit(0, 0)
    d = wait_dialog(qtbot, s)
    text = " ".join(l.text() for l in d.findChildren(QLabel))
    assert "Not available in the approved data" in text
    for name in ("Created date", "Order lines", "Receipts and received quantities", "Receipt status"):
        assert name + ":" in text
    assert "never shown as received or unreceived" in text


def test_the_open_button_uses_the_configured_address_and_the_record_id(qtbot, orders_section):
    s = orders_section()
    s.table.cellClicked.emit(column(s.table, 0).index("P004"), 0)
    d = wait_dialog(qtbot, s)
    assert d.open_button.text() == "Open in Odoo" and d.open_button.isEnabled() and d.open_in_source() is True
    assert s.opened == ["https://odoo.example.test/web#id=4&model=purchase.order&view_type=form"]
    assert "P004" not in s.opened[0]                                                         # never built from the order number


def test_without_a_configured_address_the_button_is_disabled_and_says_why(qtbot, fast_hasher, runner):
    e = PurchaseEnv(rows=ROWS, web_base=None)
    try:
        proxy = Proxy(e)
        s = OrdersSection(theme.LIGHT, api_for(proxy), runner, today_fn=lambda: TODAY, opener=lambda u: True)
        qtbot.addWidget(s)
        s.show()
        s.ensure_loaded()
        qtbot.waitUntil(lambda: s.table.rowCount() > 0, timeout=8000)
        s.table.cellClicked.emit(0, 0)
        d = wait_dialog(qtbot, s)
        assert not d.open_button.isEnabled() and d.link_label.text() and d.open_in_source() is False
    finally:
        e.engine.dispose()


def test_a_failed_read_shows_a_useful_error_and_no_data(qtbot, env, orders_section):
    proxy = Proxy(env)
    s = orders_section(proxy)
    proxy.override["/purchases/3"] = 404
    s.table.cellClicked.emit(column(s.table, 0).index("P003"), 0)
    qtbot.waitUntil(lambda: s.detail_dialog.message.isVisible(), timeout=8000)
    d = s.detail_dialog
    assert d.message.text().startswith("This order could not be opened:") and d.row is None and not d.open_button.isEnabled()
    assert not d.values


def test_an_ended_session_is_reported_to_the_window(qtbot, env, orders_section):
    proxy = Proxy(env)
    s = orders_section(proxy)
    proxy.override["/purchases/3"] = 401
    with qtbot.waitSignal(s.session_expired, timeout=8000):
        s.table.cellClicked.emit(column(s.table, 0).index("P003"), 0)
    assert s.detail_dialog.expired and "session has ended" in s.detail_dialog.message.text()


def test_closing_before_the_answer_arrives_is_harmless(qtbot, env, orders_section, runner):
    proxy = Proxy(env)
    s = orders_section(proxy)
    gate = proxy.gate["/purchases/3"] = threading.Event()
    try:
        s.table.cellClicked.emit(column(s.table, 0).index("P003"), 0)
        qtbot.waitUntil(lambda: proxy.count("/purchases/3") == 1, timeout=8000)
        s.detail_dialog.close()
        gate.set()
        qtbot.waitUntil(lambda: runner.pending == 0, timeout=8000)
        assert s.detail_dialog.row is None and not s.detail_dialog.loaded
    finally:
        gate.set()


def test_opening_a_second_order_replaces_the_first_window(qtbot, orders_section):
    s = orders_section()
    s.table.cellClicked.emit(0, 0)
    first = wait_dialog(qtbot, s)
    s.table.cellClicked.emit(1, 0)
    qtbot.waitUntil(lambda: s.detail_dialog is not first and s.detail_dialog.loaded, timeout=8000)
    assert not first.isVisible() and s.detail_dialog.isVisible() and s.detail_dialog.row.id != first.row.id


# ======================================================================== the other tables open the same window
def _section(qtbot, env, runner, cls, **kw):
    proxy = Proxy(env)
    s = cls(theme.get_tokens("light"), api_for(proxy), runner, **kw)
    qtbot.addWidget(s)
    s.resize(1200, 1400)
    s.show()
    s.proxy = proxy
    s.ensure_loaded()
    return s


def test_the_attention_table_numbers_open_the_window(qtbot, env, runner):
    s = _section(qtbot, env, runner, AttentionSection)
    qtbot.waitUntil(lambda: s.loaded and not s.loading and s.table.rowCount() > 0, timeout=8000)
    item = s.table.item(0, 0)
    assert item.font().underline() and item.data(Qt.UserRole) is not None
    s.table.cellClicked.emit(0, 0)
    d = wait_dialog(qtbot, s)
    assert d.row.id == item.data(Qt.UserRole) and d.title_label.text() == "Purchase order " + item.text()


def test_the_supplier_orders_table_numbers_open_the_window(qtbot, env, runner):
    s = _section(qtbot, env, runner, SupplierSection)
    qtbot.waitUntil(lambda: s.loaded and not s.loading and s.table.rowCount() > 0, timeout=8000)
    s.select_supplier(11)
    qtbot.waitUntil(lambda: s.orders_table.rowCount() == 6 and s.orders_table.isVisible(), timeout=8000)
    item = s.orders_table.item(0, 0)
    assert item.font().underline()
    s.orders_table.cellClicked.emit(0, 0)
    d = wait_dialog(qtbot, s)
    assert d.row.id == item.data(Qt.UserRole) == 11 and d.values["Supplier"].text() == "Beta GmbH"


def test_the_follow_up_orders_table_numbers_open_the_window(qtbot, env, runner):
    s = _section(qtbot, env, runner, FollowUpSection)
    qtbot.waitUntil(lambda: s.loaded and not s.loading and s.people_table.rowCount() == 3, timeout=8000)
    s.select_person(1)
    qtbot.waitUntil(lambda: s.orders_table.rowCount() == 2 and s.orders_table.isVisible(), timeout=8000)
    assert s.orders_table.item(0, 0).font().underline()
    s.orders_table.cellClicked.emit(0, 0)
    d = wait_dialog(qtbot, s)
    assert d.row.id == 3 and d.values["Responsible buyer"].text() == "Buyer Ben"


# ======================================================================== the date-based views
def numbers(s):
    return column(s.table, 0)


def view(qtbot, orders_section, **preset):
    s = orders_section(**preset)
    return s


def test_scheduled_deliveries_view_lists_confirmed_open_orders_due_today_or_later(qtbot, orders_section):
    s = orders_section(preset={"group": "open", "schedule": "on_time", "sort": "expected_date", "direction": "asc"},
                       title="Scheduled deliveries")
    assert numbers(s) == ["P002", "P014"] and s.schedule_combo.currentData() == "on_time"
    assert s.proxy.params(LIST)[-1] == {"page": "1", "page_size": "25", "date_field": "order", "group": "open", "schedule": "on_time",
                                        "sort": "expected_date", "direction": "asc"}
    assert column(s.table, 7) == ["Approaching (today)", "Scheduled (18 d)"]


def test_the_date_passed_view_never_calls_orders_late_or_unreceived(qtbot, orders_section):
    s = orders_section(preset={"group": "open", "schedule": "passed", "sort": "expected_date", "direction": "asc"},
                       title="Scheduled date passed")
    assert numbers(s) == ["P004", "P003", "P013", "P001"]
    assert column(s.table, 7) == ["Date passed (104 d ago)", "Date passed (30 d ago)", "Date passed (4 d ago)", "Date passed (1 d ago)"]
    text = " ".join(l.text() for l in s.findChildren(QLabel)).lower()
    assert "unreceived" in text and "not a finding that an order is late" in text           # said only to deny it
    assert not any("late" in t.lower().split() for t in column(s.table, 7))


def test_the_older_than_three_days_view_shows_age_separately(qtbot, orders_section):
    s = orders_section(preset={"group": "open", "age": "over_3", "sort": "order_date", "direction": "asc"}, title="Orders older than 3 days")
    assert numbers(s) == ["P004", "P003", "P008", "P009", "P001", "P002", "P005", "P013", "P014", "P010", "P011"]
    ages = dict(zip(numbers(s), column(s.table, 5)))
    assert ages["P004"] == "135" and ages["P011"] == "7" and ages["P002"] == "13"
    schedule = dict(zip(numbers(s), column(s.table, 7)))
    assert schedule["P002"] == "Approaching (today)" and schedule["P004"] == "Date passed (104 d ago)"   # old is not the same as delayed
    assert "P012" not in numbers(s)                                                         # no order date, no age


def test_the_age_and_schedule_boxes_filter_on_the_server(qtbot, orders_section):
    s = orders_section()
    s.age_combo.setCurrentIndex(s.age_combo.findData("over_15"))
    s.apply_filters()
    qtbot.waitUntil(lambda: numbers(s) == ["P003", "P004", "P007", "P006"], timeout=8000)
    assert s.proxy.params(LIST)[-1]["age"] == "over_15"
    s.age_combo.setCurrentIndex(0)
    s.schedule_combo.setCurrentIndex(s.schedule_combo.findData("none"))
    s.apply_filters()
    qtbot.waitUntil(lambda: numbers(s) == ["P005"], timeout=8000)
    assert s.proxy.params(LIST)[-1]["schedule"] == "none" and "age" not in s.proxy.params(LIST)[-1]
    assert s.status_label.text() == "1 purchase order(s) match."


def test_clear_filters_returns_to_the_views_own_starting_point(qtbot, orders_section):
    s = orders_section(preset={"group": "open", "schedule": "passed", "sort": "expected_date", "direction": "asc"})
    s.search_edit.setText("P00")
    s.age_combo.setCurrentIndex(s.age_combo.findData("over_15"))
    s.apply_filters()
    qtbot.waitUntil(lambda: numbers(s) == ["P004", "P003"], timeout=8000)
    s.clear_filters()
    qtbot.waitUntil(lambda: numbers(s) == ["P004", "P003", "P013", "P001"], timeout=8000)
    assert s.search_edit.text() == "" and s.age_combo.currentIndex() == 0 and s.schedule_combo.currentData() == "passed"


def test_the_client_refuses_unknown_age_and_schedule_values(env):
    api = api_for(Proxy(env))
    for kwargs in ({"age": "over_30"}, {"schedule": "late"}, {"schedule": "overdue"}, {"age": "x; drop"}):
        with pytest.raises(RejectedRequest):
            api.list_purchases(**kwargs)


# ======================================================================== receipt tracking and the page
def test_receipt_tracking_states_that_the_data_is_missing_and_shows_no_figures(qtbot):
    s = ReceiptSection(theme.LIGHT)
    qtbot.addWidget(s)
    texts = [l.text() for l in s.findChildren(QLabel)]
    assert rs.HEADLINE in texts and any("never treated as received" in t for t in texts)
    for needed in ("receipt status", "received quantity", "ordered quantity", "scheduled date"):
        assert any(needed in t for t in texts), needed
    assert s.requests_started == 0 and not [t for t in texts if re.fullmatch(r"\d+(\.\d+)?%?", t.strip())]
    assert s.ensure_loaded() is None and s.invalidate() is None


def test_the_page_loads_each_view_lazily_once(qtbot, runner, env):
    proxy = Proxy(env)
    page = PurchaseAnalyticsPage(theme.get_tokens("light"), api_for(proxy), runner)
    qtbot.addWidget(page)
    page.show()
    assert proxy.requests == []
    assert page.sections["receipts"].requests_started == 0
    for key, expected in (("scheduled", 2), ("passed", 4), ("older", 11)):
        page.show_section(key)
        qtbot.waitUntil(lambda k=key, n=expected: page.sections[k].table.rowCount() == n, timeout=8000)
    assert [q.get("schedule") or q.get("age") for p, q in proxy.requests if p == LIST] == ["on_time", "passed", "over_3"]
    before = len(proxy.requests)
    page.show_section("passed")
    page.ensure_loaded()
    qtbot.wait(100)
    assert len(proxy.requests) == before


# ======================================================================== source rules
def test_the_new_modules_have_no_forbidden_constructs_and_no_hardcoded_colours():
    for name in ("purchase_detail", "receipt_section"):
        src = (ROOT / f"desktop/ui/{name}.py").read_text()
        assert not re.findall(r"#[0-9a-fA-F]{3,8}\b", src), name
        for banned in ("httpx", "sqlite", "psycopg", "os.environ", "subprocess", "QSettings", "logging", "xmlrpc", "from app", ".post(",
                       ".put(", ".patch(", ".delete("):
            assert banned not in src, (name, banned)
    assert set(re.findall(r"api\.(\w+)\(", (ROOT / "desktop/ui/purchase_detail.py").read_text())) == {"get_purchase_summary", "get_purchase"}
    assert "_api" not in (ROOT / "desktop/ui/receipt_section.py").read_text().replace("api=None", "")
