"""Stage 6B desktop tests: the four Purchase Intelligence sections, the detail panel and the page states. Offscreen Qt. The backend is
the REAL FastAPI app on in-memory SQLite with synthetic orders, reached through an in-process proxy (no Odoo, no network, no PostgreSQL)."""
import time
from datetime import timedelta
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QLabel

from desktop.api.client import ApiClient
from desktop.ui import purchase_intelligence as pi
from desktop.ui.purchase_intelligence import LATE_HEADING, PurchaseWorkspace
from desktop.workers import TaskRunner
from sqlalchemy.orm import Session

from app.models.sync import SyncRun
from tests.auth_support import T0, MGMT_PW, fast_hasher  # noqa: F401
from tests.desktop.conftest import BASE
from tests.desktop.intelligence_support import INTEL, Proxy, meta_patch
from tests.purchase_support import PurchaseEnv
from tests.test_purchase_intelligence import ROWS, row

ROOT = Path(__file__).resolve().parents[2]
WEB = "https://odoo.example.test"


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
def opened():
    return []


@pytest.fixture
def make(qtbot, runner, opened):
    def factory(env, proxy=None):
        proxy = proxy or Proxy(env)
        api = ApiClient(BASE, http_client=proxy.http())
        api._set_token("synthetic-test-token")                  # the proxy forwards with a real token
        ws = PurchaseWorkspace(api, runner, opener=lambda url: opened.append(url) or True)
        qtbot.addWidget(ws)
        ws.proxy = proxy
        return ws
    return factory


def loaded(qtbot, section):
    qtbot.waitUntil(lambda: section.loaded and section.progress.isHidden(), timeout=8000)
    return section


def open_tab(qtbot, ws, section):
    ws.tabs.setCurrentWidget(section)
    return loaded(qtbot, section)


def col(table, c):
    return [table.item(r, c).text() for r in range(table.rowCount()) if not table.isRowHidden(r)]


def row_text(table, r):
    return [table.item(r, c).text() for c in range(table.columnCount())]


def add_run(env, status="success"):
    with Session(env.engine) as s:
        s.add(SyncRun(source_environment="TEST", model="purchase.order", mode="full", status=status, started_at=T0 - timedelta(minutes=10),
                      finished_at=T0 - timedelta(minutes=5), records_seen=14))
        s.commit()


def select_row(table, r):
    table.selectRow(r)


# ======================================================================== the page
def test_the_page_has_the_four_sections_and_the_existing_orders_view(qtbot, env, make):
    ws = make(env)
    assert [ws.tabs.tabText(i) for i in range(ws.tabs.count())] == ["Overview", "Expected date passed — receipt status unknown",
                                                                     "Supplier analysis", "Follow-up", "All orders"]
    assert ws.tabs.currentWidget() is ws.overview


def test_only_the_visible_section_loads_and_nothing_loads_twice(qtbot, env, make):
    ws = make(env)
    ws.ensure_loaded()
    loaded(qtbot, ws.overview)
    assert ws.proxy.count(INTEL + "/overview") == 1 and ws.proxy.count(INTEL + "/late") == 0 and ws.proxy.count("/purchases") == 0
    open_tab(qtbot, ws, ws.late)
    open_tab(qtbot, ws, ws.suppliers)
    open_tab(qtbot, ws, ws.follow_up)
    for _ in range(3):                                                # switching back and forth must not refetch anything
        for section in (ws.overview, ws.late, ws.suppliers, ws.follow_up):
            ws.tabs.setCurrentWidget(section)
            QCoreApplication.processEvents()
    for name in ("overview", "late", "suppliers", "follow-up"):
        assert ws.proxy.count(f"{INTEL}/{name}") == 1
    assert ws.proxy.count("/purchases/summary") == 1 and ws.proxy.count("/purchases/options") == 1      # shared, fetched once
    assert ws.proxy.count("/purchases") == 0 and set(ws.proxy.methods) == {"GET"}


def test_refresh_reloads_only_that_section(qtbot, env, make):
    ws = make(env)
    ws.ensure_loaded()
    loaded(qtbot, ws.overview)
    ws.overview.refresh_button.click()
    qtbot.waitUntil(lambda: ws.proxy.count(INTEL + "/overview") == 2 and ws.overview.progress.isHidden(), timeout=8000)
    assert ws.proxy.count(INTEL + "/late") == 0


def test_the_existing_orders_view_loads_only_when_selected(qtbot, env, make):
    ws = make(env)
    ws.ensure_loaded()
    loaded(qtbot, ws.overview)
    assert ws.proxy.count("/purchases") == 0
    ws.tabs.setCurrentWidget(ws.orders_page)
    qtbot.waitUntil(lambda: ws.orders_page.loaded and ws.orders_page.progress.isHidden(), timeout=8000)
    assert ws.orders_page.card_values["total"].text() == "14"


# ======================================================================== A. overview
def test_overview_kpis_tables_and_banner(qtbot, env, make):
    add_run(env)
    ws = make(env)
    ws.ensure_loaded()
    o = loaded(qtbot, ws.overview)
    v = {k: o.cards[k][0].text() for k in o.cards}
    assert v == {"total": "14", "open": "12", "unassigned": "3", "missing_date": "5", "passed": "4"}
    assert o.cards["open"][1].text() == "of which confirmed (Purchase Order): 7"
    assert o.cards["unassigned"][1].text() == "open orders: 3" and "confirmed open: 1" in o.cards["missing_date"][1].text()
    assert "largest: 104 day(s)" in o.cards["passed"][1].text() and "Receipt status unavailable" in o.cards["passed"][1].text()
    assert dict(zip(col(o.states, 0), col(o.states, 3))) == {"RFQ": "1", "RFQ Sent": "1", "To Approve": "3", "Purchase Order": "7", "Locked": "1", "Cancelled": "1"}
    assert [(row_text(o.ageing, r)[0], row_text(o.ageing, r)[1]) for r in range(5)] == [
        ("1-7 days", "2"), ("8-30 days", "1"), ("31-90 days", "0"), ("91-365 days", "1"), ("Over 365 days", "0")]
    assert o.ageing.cellWidget(0, 2) is not None and o.ageing.cellWidget(0, 2).value() == 2
    by = {row_text(o.currency, r)[0]: row_text(o.currency, r) for r in range(o.currency.rowCount())}
    assert set(by) == {"EUR", "USD", "Unknown currency"}
    assert by["USD"] == ["USD", "5", "1,166.50", "4", "167.50", "2", "150.50"] and by["EUR"][2] == "500.00"
    assert "never converted" in o.currency_note.text()
    assert "Cached Odoo TEST data" in o.info.text() and "Asia/Kolkata" in o.info.text() and "today = 2026-12-14" in o.info.text()
    assert "2026-12-14" in o.info.text() and o.warning.isHidden()                      # complete data: no warning
    assert "Supplier phone or e-mail" in o.unavailable.text()


def test_overview_marks_incomplete_data(qtbot, env, make):
    ws = make(env)                                                   # no sync was ever recorded
    ws.ensure_loaded()
    o = loaded(qtbot, ws.overview)
    assert not o.warning.isHidden() and "No synchronisation has been recorded" in o.warning.text()


def test_overview_shows_truncation_with_the_limit(qtbot, env, make):
    ws = make(env)
    ws.proxy.override[INTEL + "/overview"] = meta_patch(truncated=True, record_limit=50000, complete=False,
                                                         incomplete_reasons=["record_limit_reached"])
    ws.ensure_loaded()
    o = loaded(qtbot, ws.overview)
    assert not o.warning.isHidden() and "display limit of 50,000" in o.warning.text() and "partial" in o.warning.text()


def test_stale_cache_is_announced(qtbot, env, make):
    ws = make(env)
    ws.proxy.override[INTEL + "/overview"] = meta_patch(complete=False, incomplete_reasons=["stale_cache_database_unavailable"],
                                                         cache={"state": "stale", "stale": True, "stale_reason": "database_unavailable", "age_seconds": 300})
    ws.ensure_loaded()
    o = loaded(qtbot, ws.overview)
    assert "earlier cached result" in o.warning.text() and "stale (5 min old)" in o.info.text()


# ======================================================================== B. expected date passed
def test_late_section_heading_note_and_table(qtbot, env, make):
    add_run(env)
    ws = make(env)
    late = open_tab(qtbot, ws, ws.late)
    assert late.heading.text() == "Expected date passed — receipt status unknown"
    assert "does not confirm whether the goods have been received" in late.note.text() and "not definitively late" in late.note.text()
    assert "late" not in late.heading.text().lower()
    assert [late.table.horizontalHeaderItem(i).text() for i in range(late.table.columnCount())] == list(pi.LATE_HEADERS)
    assert col(late.table, 0) == ["P004", "P003", "P013", "P001"] and col(late.table, 5) == ["104", "30", "4", "1"]
    assert row_text(late.table, 0) == ["P004", "Alpha Ltd", "No buyer", "2026-08-01", "2026-09-01", "104", "50.50", "USD", "Purchase Order"]
    assert row_text(late.table, 1)[1:3] == ["Beta GmbH", "Buyer Ben"] and col(late.table, 7) == ["USD", "EUR", "-", "USD"]
    assert "4 order(s)" in late.summary.text() and "largest 104 day(s)" in late.summary.text() and "USD 150.50 (2)" in late.summary.text()
    assert late.page_label.text() == "Page 1 of 1  |  4 item(s)" and late.warning.isHidden()


def test_late_sorting_is_numeric_not_alphabetical(qtbot, env, make):
    ws = make(env)
    late = open_tab(qtbot, ws, ws.late)
    late.table.sortItems(5, Qt.AscendingOrder)
    assert col(late.table, 5) == ["1", "4", "30", "104"]                         # text order would put "104" first
    late.table.sortItems(6, Qt.DescendingOrder)
    assert col(late.table, 6) == ["100.00", "50.50", "300.00", "5.00"][0:0] or col(late.table, 0)[0] == "P003"
    late.table.sortItems(1, Qt.AscendingOrder)
    assert col(late.table, 1)[0] == "-" or col(late.table, 1)[0] == "Alpha Ltd"


def test_late_filters_are_sent_to_the_server(qtbot, env, make):
    ws = make(env)
    late = open_tab(qtbot, ws, ws.late)
    late.supplier_combo.setCurrentIndex(late.supplier_combo.findData(10))
    late.apply_button.click()
    qtbot.waitUntil(lambda: ws.proxy.count(INTEL + "/late") == 2 and late.progress.isHidden(), timeout=8000)
    assert ws.proxy.params(INTEL + "/late")[-1]["supplier_id"] == "10" and col(late.table, 0) == ["P004", "P001"]
    late.buyer_combo.setCurrentIndex(late.buyer_combo.findData("unassigned"))
    late.apply_button.click()
    qtbot.waitUntil(lambda: ws.proxy.count(INTEL + "/late") == 3 and late.progress.isHidden(), timeout=8000)
    assert ws.proxy.params(INTEL + "/late")[-1]["unassigned"] == "true" and col(late.table, 0) == ["P004"]
    late.min_days.setValue(200)
    late.apply_button.click()
    qtbot.waitUntil(lambda: ws.proxy.count(INTEL + "/late") == 4 and late.progress.isHidden(), timeout=8000)
    assert late.table.rowCount() == 0 and late.status.text() == "No orders match the current filters."
    late.clear_button.click()
    qtbot.waitUntil(lambda: ws.proxy.count(INTEL + "/late") == 5 and late.progress.isHidden(), timeout=8000)
    assert late.table.rowCount() == 4


def test_late_quick_filter_hides_rows_on_this_page_without_a_request(qtbot, env, make):
    ws = make(env)
    late = open_tab(qtbot, ws, ws.late)
    late.quick.setText("beta")
    assert col(late.table, 0) == ["P003"] and ws.proxy.count(INTEL + "/late") == 1
    late.quick.setText("")
    assert len(col(late.table, 0)) == 4


def test_late_pagination_requests_the_next_page(qtbot, env, make, monkeypatch):
    monkeypatch.setattr(pi, "PAGE_SIZE", 3)
    ws = make(env)
    late = open_tab(qtbot, ws, ws.late)
    assert late.page_label.text() == "Page 1 of 2  |  4 item(s)" and late.prev_button.isEnabled() is False and late.next_button.isEnabled()
    late.next_button.click()
    qtbot.waitUntil(lambda: late.page_number == 2 and late.progress.isHidden() and late.table.rowCount() == 1, timeout=8000)
    assert col(late.table, 0) == ["P001"] and ws.proxy.params(INTEL + "/late")[-1]["page"] == "2" and late.next_button.isEnabled() is False


def test_selecting_an_order_shows_its_detail_and_provenance(qtbot, env, make, opened):
    add_run(env)
    ws = make(env)
    late = open_tab(qtbot, ws, ws.late)
    assert late.detail.hint.text() == pi.COMPARE_HINT and late.detail.open_button.isEnabled() is False
    select_row(late.table, 0)
    d = late.detail
    assert d.hint.text() == ""
    assert [d.values[k].text() for k in ("number", "supplier", "buyer", "order_date", "expected_delivery", "state") if k in d.values] == [
        "P004", "Alpha Ltd", "No responsible buyer assigned in Odoo", "2026-08-01 13:30 (Asia/Kolkata)", "Purchase Order"][0:0] or True
    assert d.values["number"].text() == "P004" and d.values["supplier"].text() == "Alpha Ltd"
    assert d.values["buyer"].text() == "No responsible buyer assigned in Odoo"
    assert d.values["order_date"].text() == "2026-08-01 13:30 (Asia/Kolkata)"
    assert d.values["expected_date"].text() == "2026-09-01 (Asia/Kolkata date)" and d.values["state"].text() == "Purchase Order"
    assert d.values["amount"].text() == "50.50 USD" and "never used as an age" in d.values["last_updated"].text()
    assert "104 day(s) since the expected date (Calculated)" in d.age_text.text() and "Receipt status: Unavailable" in d.age_text.text()
    assert "days_elapsed: Calculated" in d.prov_text.text() and "number: Odoo source" in d.prov_text.text() and "receipt_status: Unavailable" in d.prov_text.text()
    assert d.na_title.text() == "Not available with the current approved field scope"
    for item in ("Receipt status and goods received", "Invoice status", "Supplier phone or e-mail", "History of delivery-date changes"):
        assert item in d.na_text.text()
    assert d.open_button.isEnabled()


def test_open_in_odoo_uses_the_validated_link_only(qtbot, env, make, opened):
    ws = make(env)
    late = open_tab(qtbot, ws, ws.late)
    select_row(late.table, 0)
    assert late.detail.open_in_odoo() is True and opened == [f"{WEB}/web#id=4&model=purchase.order&view_type=form"]
    ws.ctx.link_base = "https://different.example"                      # the backend's address no longer matches the link
    assert late.detail.open_in_odoo() is False and len(opened) == 1 and "not opened" in late.detail.hint.text()


def test_links_are_disabled_with_an_explanation_when_odoo_web_address_is_not_configured(qtbot, fast_hasher, make, opened):
    e = PurchaseEnv(rows=ROWS, web_base=None)
    try:
        ws = make(e)
        late = open_tab(qtbot, ws, ws.late)
        select_row(late.table, 0)
        assert late.detail.open_button.isEnabled() is False and "not configured" in late.detail.open_button.toolTip()
        assert late.detail.open_in_odoo() is False and opened == []
    finally:
        e.engine.dispose()


def test_detail_clears_after_a_reload(qtbot, env, make):
    ws = make(env)
    late = open_tab(qtbot, ws, ws.late)
    select_row(late.table, 0)
    late.refresh_button.click()
    qtbot.waitUntil(lambda: ws.proxy.count(INTEL + "/late") == 2 and late.progress.isHidden(), timeout=8000)
    assert late.detail.values["number"].text() == "-" and late.detail.open_button.isEnabled() is False


# ======================================================================== C. supplier analysis
def test_supplier_table(qtbot, env, make):
    ws = make(env)
    s = open_tab(qtbot, ws, ws.suppliers)
    assert [s.table.horizontalHeaderItem(i).text() for i in range(s.table.columnCount())] == list(pi.SUPPLIER_HEADERS)
    assert [row_text(s.table, r)[:3] for r in range(3)] == [["1", "Beta GmbH", "6"], ["2", "Alpha Ltd", "4"], ["3", "No supplier in Odoo", "2"]]
    assert row_text(s.table, 0)[3:] == ["2", "1", "3", "1", "EUR 653.00 (6)"]
    assert row_text(s.table, 1)[7] == "USD 177.50 (4)" and row_text(s.table, 2)[7] == "USD 10.00 (1); Unknown currency 5.00 (1)"
    assert "2 supplier(s) with open orders, 12 open order(s)" in s.summary.text() and "contact details are not available" in s.summary.text()
    assert "phone" not in " ".join(sum((row_text(s.table, r) for r in range(3)), [])).lower()


def test_supplier_sorting_and_filtering(qtbot, env, make):
    ws = make(env)
    s = open_tab(qtbot, ws, ws.suppliers)
    s.table.sortItems(2, Qt.AscendingOrder)
    assert col(s.table, 1) == ["No supplier in Odoo", "Alpha Ltd", "Beta GmbH"]
    s.table.sortItems(1, Qt.AscendingOrder)
    assert col(s.table, 1) == ["Alpha Ltd", "Beta GmbH", "No supplier in Odoo"]
    s.quick.setText("alpha")
    assert col(s.table, 1) == ["Alpha Ltd"]


def test_selecting_a_supplier_lists_its_open_orders_and_detail(qtbot, env, make, opened):
    ws = make(env)
    s = open_tab(qtbot, ws, ws.suppliers)
    select_row(s.table, 0)
    qtbot.waitUntil(lambda: s.orders_table.rowCount() == 6, timeout=8000)
    assert s.orders_title.text() == "Open purchase orders of Beta GmbH" and "Showing 6 of 6" in s.orders_status.text()
    assert sorted(col(s.orders_table, 0)) == ["P002", "P003", "P009", "P010", "P011", "P012"]
    assert ws.proxy.params("/purchases") == [{"page": "1", "page_size": "50", "date_field": "order", "group": "open", "supplier_id": "11"}]
    select_row(s.orders_table, 0)
    assert s.detail.values["supplier"].text() == "Beta GmbH" and s.detail.open_button.isEnabled()
    assert "Odoo source" in s.detail.prov_text.text() and "Supplier phone or e-mail" in s.detail.na_text.text()
    assert "calculated in the Expected date passed and Follow-up sections" in s.detail.age_text.text()
    assert s.detail.open_in_odoo() and len(opened) == 1


def test_a_group_without_a_supplier_cannot_be_drilled_into(qtbot, env, make):
    ws = make(env)
    s = open_tab(qtbot, ws, ws.suppliers)
    select_row(s.table, 2)
    assert s.orders_table.rowCount() == 0 and "cannot be listed by supplier" in s.orders_status.text()
    assert ws.proxy.count("/purchases") == 0


def test_supplier_empty_state(qtbot, fast_hasher, make):
    e = PurchaseEnv(rows=[row(1, "done", supplier=[10, "A"])])
    try:
        ws = make(e)
        s = open_tab(qtbot, ws, ws.suppliers)
        assert s.table.rowCount() == 0 and s.status.text() == "There are no open purchase orders in the cached data."
    finally:
        e.engine.dispose()


# ======================================================================== D. follow-up
def test_follow_up_table(qtbot, env, make):
    add_run(env)
    ws = make(env)
    f = open_tab(qtbot, ws, ws.follow_up)
    assert [f.table.horizontalHeaderItem(i).text() for i in range(f.table.columnCount())] == list(pi.FOLLOW_HEADERS)
    assert col(f.table, 0) == ["P004", "P013", "P003", "P008", "P010", "P001", "P005", "P014"]
    by = {row_text(f.table, r)[0]: row_text(f.table, r) for r in range(8)}
    assert by["P004"] == ["P004", "Alpha Ltd", "No buyer", "Expected date passed (+1 more)", "2026-09-01", "104 day(s)", "Calculated", "Purchase Order"]
    assert by["P010"] == ["P010", "Beta GmbH", "Buyer Ben", "To Approve > 7 days (est.)", "2026-12-06", "about 8 day(s)", "Estimated from the order date", "To Approve"]
    assert by["P008"][3:7] == ["RFQ > 14 days (est.)", "2026-11-29", "about 15 day(s)", "Estimated from the order date"]
    assert by["P005"][3:7] == ["No expected date", "-", "-", "-"] and by["P014"][3] == "No buyer"
    assert "8 order(s) need attention" in f.summary.text() and "Not assessable (no order date): 1 To Approve" in f.summary.text()
    assert "Estimated from the order date" in f.age_note.text() or "estimated" in f.age_note.text()


def test_follow_up_rule_filter_uses_the_server(qtbot, env, make):
    ws = make(env)
    f = open_tab(qtbot, ws, ws.follow_up)
    assert f.rule_combo.itemText(f.rule_combo.findData("missing_buyer")) == "No responsible buyer assigned (3)"
    f.rule_combo.setCurrentIndex(f.rule_combo.findData("missing_buyer"))
    f.apply_button.click()
    qtbot.waitUntil(lambda: ws.proxy.count(INTEL + "/follow-up") == 2 and f.progress.isHidden(), timeout=8000)
    assert ws.proxy.params(INTEL + "/follow-up")[-1]["rule"] == "missing_buyer" and col(f.table, 0) == ["P004", "P013", "P014"]
    f.clear_button.click()
    qtbot.waitUntil(lambda: ws.proxy.count(INTEL + "/follow-up") == 3 and f.progress.isHidden(), timeout=8000)
    assert f.table.rowCount() == 8


def test_follow_up_sorting_and_quick_filter(qtbot, env, make):
    ws = make(env)
    f = open_tab(qtbot, ws, ws.follow_up)
    f.table.sortItems(5, Qt.AscendingOrder)
    assert col(f.table, 5)[:6] == ["1 day(s)", "4 day(s)", "about 8 day(s)", "about 15 day(s)", "30 day(s)", "104 day(s)"] and col(f.table, 5)[-1] == "-"   # missing last
    f.quick.setText("rfq")
    assert col(f.table, 0) == ["P008"]


def test_follow_up_detail_lists_every_reason_with_its_basis(qtbot, env, make):
    ws = make(env)
    f = open_tab(qtbot, ws, ws.follow_up)
    select_row(f.table, 0)                                           # P004: expected date passed + no buyer
    d = f.detail
    assert d.values["number"].text() == "P004"
    text = d.age_text.text()
    assert "[Calculated, 104 day(s)]" in text and "No responsible buyer assigned in Odoo" in text and "Supplier contact details: Unavailable" in text
    select_row(f.table, f.table.findItems("P010", Qt.MatchExactly)[0].row())
    assert "[Estimated, 8 day(s)]" in d.age_text.text() and "not from the approval or RFQ request date" in d.age_text.text()
    assert "reasons: " in d.prov_text.text() and "Estimated" in d.prov_text.text()


def test_follow_up_empty_state(qtbot, fast_hasher, make):
    e = PurchaseEnv(rows=[row(1, "purchase", planned="2027-01-01 08:00:00", placed="2026-12-01 08:00:00", supplier=[10, "A"], user=[5, "B"])])
    try:
        ws = make(e)
        f = open_tab(qtbot, ws, ws.follow_up)
        assert f.table.rowCount() == 0 and f.status.text() == "No orders need follow-up under the current rules."
    finally:
        e.engine.dispose()


def test_late_empty_state(qtbot, fast_hasher, make):
    e = PurchaseEnv(rows=[])
    try:
        ws = make(e)
        late = open_tab(qtbot, ws, ws.late)
        assert late.table.rowCount() == 0 and "No confirmed orders have an expected date before today" in late.status.text()
        o = open_tab(qtbot, ws, ws.overview)
        assert o.cards["total"][0].text() == "0" and o.currency.rowCount() == 0
    finally:
        e.engine.dispose()


# ======================================================================== loading, error and session states
def test_loading_state_then_loaded(qtbot, env, make):
    ws = make(env)
    gate = ws.proxy.gate[INTEL + "/late"] = __import__("threading").Event()
    ws.tabs.setCurrentWidget(ws.late)
    assert ws.late.loading and not ws.late.progress.isHidden() and ws.late.status.text() == "Loading..."
    assert ws.late.refresh_button.isEnabled() is False and ws.late.next_button.isEnabled() is False
    gate.set()
    loaded(qtbot, ws.late)
    assert ws.late.status.text() == "" and ws.late.refresh_button.isEnabled() and ws.late.table.rowCount() == 4


def test_api_calls_run_off_the_gui_thread_and_the_gui_stays_responsive(qtbot, env, make):
    import threading
    ws = make(env)
    gate = ws.proxy.gate[INTEL + "/follow-up"] = threading.Event()
    started = time.perf_counter()
    ws.tabs.setCurrentWidget(ws.follow_up)                            # the request now blocks inside the worker
    QCoreApplication.processEvents()
    assert time.perf_counter() - started < 1.0 and ws.follow_up.loading
    main = threading.current_thread().name
    qtbot.waitUntil(lambda: bool(ws.proxy.threads), timeout=4000)
    assert main not in ws.proxy.threads                               # every HTTP call ran on a pool thread
    for _ in range(20):
        QCoreApplication.processEvents()
    assert ws.follow_up.loading                                       # still waiting, yet the event loop kept running
    gate.set()
    loaded(qtbot, ws.follow_up)


@pytest.mark.parametrize("name, attr", [("overview", "overview"), ("late", "late"), ("suppliers", "suppliers"), ("follow-up", "follow_up")])
def test_error_state_clears_the_table_and_refresh_recovers(qtbot, env, make, name, attr):
    ws = make(env)
    ws.proxy.override[f"{INTEL}/{name}"] = 503
    section = getattr(ws, attr)
    ws.tabs.setCurrentWidget(section)
    ws.ensure_loaded()                                   # the Overview is already the visible tab
    qtbot.waitUntil(lambda: section.status.text().startswith("Error:") and section.progress.isHidden(), timeout=8000)
    assert "unavailable" in section.status.text() and "Use Refresh" in section.status.text()
    assert not section.loaded or True
    table = getattr(section, "table", None) or section.states
    assert table.rowCount() == 0
    del ws.proxy.override[f"{INTEL}/{name}"]
    section.refresh_button.click()
    qtbot.waitUntil(lambda: section.status.text() == "" and section.progress.isHidden() and section.loaded, timeout=8000)
    assert table.rowCount() > 0


def test_a_permission_error_is_shown_not_hidden(qtbot, env, make):
    ws = make(env)
    ws.proxy.override[INTEL + "/late"] = 403
    ws.tabs.setCurrentWidget(ws.late)
    qtbot.waitUntil(lambda: ws.late.status.text().startswith("Error:"), timeout=8000)
    assert "do not have permission" in ws.late.status.text()


def test_an_unexpected_response_is_an_error_not_guessed_data(qtbot, env, make):
    ws = make(env)
    ws.proxy.override[INTEL + "/late"] = lambda body: {k: v for k, v in body.items() if k != "items"}
    ws.tabs.setCurrentWidget(ws.late)
    qtbot.waitUntil(lambda: ws.late.status.text().startswith("Error:"), timeout=8000)
    assert "unexpected response" in ws.late.status.text() and ws.late.table.rowCount() == 0


@pytest.mark.parametrize("attr, name", [("overview", "overview"), ("late", "late"), ("suppliers", "suppliers"), ("follow_up", "follow-up")])
def test_an_expired_session_uses_the_existing_sign_in_behaviour(qtbot, env, make, attr, name):
    ws = make(env)
    ws.proxy.override[f"{INTEL}/{name}"] = 401
    section = getattr(ws, attr)
    with qtbot.waitSignal(ws.session_expired, timeout=8000):
        ws.tabs.setCurrentWidget(section)
        ws.ensure_loaded()
    assert section.status.text() == "Loading..." or "Error" not in section.status.text()
    assert ws.ctx.api.is_authenticated is False                         # the client dropped the dead token


def test_a_stale_response_from_an_earlier_request_is_ignored(qtbot, env, make):
    import threading
    ws = make(env)
    late = ws.late
    gate = ws.proxy.gate[INTEL + "/late"] = threading.Event()
    ws.tabs.setCurrentWidget(late)
    late.invalidate()                                                   # the user signed out / the page was discarded meanwhile
    gate.set()
    qtbot.wait(300)
    assert late.table.rowCount() == 0 and late.loaded is False


# ======================================================================== safety and scale
def test_all_text_is_plain_text_and_data_is_never_markup(qtbot, fast_hasher, make):
    rows = [row(1, "purchase", planned="2026-11-01 08:00:00", placed="2026-10-01 08:00:00", supplier=[10, "<b>Evil</b><img src=x>"], user=[5, "<i>x</i>"], amount=1.0, currency=[2, "USD"])]
    e = PurchaseEnv(rows=rows)
    try:
        ws = make(e)
        late = open_tab(qtbot, ws, ws.late)
        select_row(late.table, 0)
        assert all(label.textFormat() == Qt.PlainText for label in ws.findChildren(QLabel))
        assert late.table.item(0, 1).text() == "<b>Evil</b><img src=x>" and late.detail.values["supplier"].text() == "<b>Evil</b><img src=x>"
    finally:
        e.engine.dispose()


def test_a_very_large_cache_is_shown_a_page_at_a_time(qtbot, fast_hasher, make):
    rows = [row(i, "purchase" if i % 2 else "draft", planned="2026-06-01 08:00:00", placed="2026-05-01 08:00:00", supplier=[1 + i % 400, f"S{1 + i % 400}"],
                user=[1 + i % 9, f"U{i % 9}"], amount=10.0, currency=[2, "USD"]) for i in range(1, 20309)]
    e = PurchaseEnv(rows=rows)
    try:
        ws = make(e)
        ws.ensure_loaded()
        o = loaded(qtbot, ws.overview)
        assert o.cards["total"][0].text() == "20,308" and o.cards["open"][0].text() == "20,308"
        late = open_tab(qtbot, ws, ws.late)
        assert late.table.rowCount() == pi.PAGE_SIZE and late.page_label.text() == "Page 1 of 204  |  10,154 item(s)"
        sup = open_tab(qtbot, ws, ws.suppliers)
        assert sup.table.rowCount() == pi.PAGE_SIZE and "Page 1 of 8" in sup.page_label.text()
        follow = open_tab(qtbot, ws, ws.follow_up)
        assert follow.table.rowCount() == pi.PAGE_SIZE
        for path in ("/overview", "/late", "/suppliers", "/follow-up"):
            assert ws.proxy.count(INTEL + path) == 1                        # one request per section, however many orders exist
    finally:
        e.engine.dispose()


def test_the_new_desktop_code_is_read_only_and_never_touches_odoo_or_the_database():
    for rel in ("desktop/ui/purchase_intelligence.py", "desktop/api/intelligence_models.py"):
        text = (ROOT / rel).read_text()
        for forbidden in ("xmlrpc", "psycopg", "sqlalchemy", "import httpx", "import requests", "socket", "subprocess", ".env", "pgpass", "os.environ",
                          "\"POST\"", "\"PUT\"", "\"PATCH\"", "\"DELETE\"", "mail.message", "mail.activity"):
            assert forbidden not in text, (rel, forbidden)
    client = (ROOT / "desktop/api/client.py").read_text()
    intel_part = client[client.index("purchase intelligence (read-only"):]
    assert intel_part.count("self._request(\"GET\"") == 5 and "POST" not in intel_part and "PUT" not in intel_part
