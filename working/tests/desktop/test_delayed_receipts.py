"""Delayed Goods Receipts desktop tests: parsers, client validation, the section (cards, filters, paging, sorting, stale responses),
the detail window and the Open in Odoo link. Offscreen Qt against the REAL backend on in-memory SQLite with invented receipts. No Odoo."""
import re
import threading
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtWidgets import QLabel

from desktop.api import receipt_models as rm
from desktop.api.client import ApiClient
from desktop.api.errors import RejectedRequest, UnexpectedResponse
from desktop.api.purchase_models import RECEIPT_MODEL, validate_record_link
from desktop.ui import delayed_receipts_section as ds, theme
from desktop.ui.delayed_receipts_section import DelayedReceiptsSection, ReceiptDetailDialog
from desktop.workers import TaskRunner
from tests.auth_support import fast_hasher  # noqa: F401
from tests.desktop.conftest import BASE
from tests.desktop.intelligence_support import Proxy
from tests.purchase_support import ROWS, PurchaseEnv
from tests.test_purchase_receipts import seed

ROOT = Path(__file__).resolve().parents[2]
LIST, SUMMARY, OPTIONS = "/purchases/receipts", "/purchases/receipts/summary", "/purchases/receipts/options"
DETAIL = "/purchases/receipts/{}"


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv(rows=ROWS)
    seed(e.engine, e.clock)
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


@pytest.fixture
def make(qtbot, runner):
    def factory(env, proxy=None, opener=None, load=True, closed=True):
        proxy = proxy or Proxy(env)
        opened = []
        s = DelayedReceiptsSection(theme.get_tokens("light"), api_for(proxy), runner, opener=opener or (lambda u: opened.append(u) or True))
        qtbot.addWidget(s)
        s.show()
        if closed:                                       # most tests below look at every state; the open-by-default tests pass closed=False
            s.set_show_closed(True, reload=False)
        s.opened, s.proxy = opened, proxy
        if load:
            s.ensure_loaded()
            qtbot.waitUntil(lambda: s.loaded, timeout=8000)
        return s
    return factory


def column(table, c):
    return [table.item(r, c).text() for r in range(table.rowCount())]


# ======================================================================== client and parsers
def test_client_methods_are_get_only_and_validate_arguments(env):
    proxy = Proxy(env)
    api = api_for(proxy)
    assert api.get_receipt_summary(view="all").total == 6 and api.get_receipt_summary().total == 4
    assert api.list_receipts(view="all").total == 6 and api.list_receipts().total == 4
    assert api.get_receipt(101).receipt.number == "WH/IN/00101"
    assert set(proxy.methods) == {"GET"}
    for bad in ({"min_delay": 4}, {"min_delay": True}, {"view": "everything"}, {"level": "x"}, {"state": "x"}, {"sort": "id"}, {"direction": "up"}, {"page": 0},
                {"page_size": 101}, {"supplier_id": 0}, {"search": "x" * 65}, {"scheduled_from": "2026"}):
        with pytest.raises(RejectedRequest):
            api.list_receipts(**bad)
    for bad_id in (0, -1, True, "1", 2**31):
        with pytest.raises(RejectedRequest):
            api.get_receipt(bad_id)
    with pytest.raises(RejectedRequest):
        api.get_receipt_summary(view="x")
    with pytest.raises(RejectedRequest):
        api.get_receipt_summary(state="x")
    assert len(proxy.requests) == 5


def test_parsers_reject_malformed_responses(env):
    api = api_for(Proxy(env))
    good = api._request("GET", LIST)
    assert rm.parse_page(good).total == 4
    for mutate in (lambda d: d.pop("meta"), lambda d: d["items"][0].update(delay_count="9"), lambda d: d["items"][0].update(delay_count=True),
                   lambda d: d["items"][0].update(delay_count=-1), lambda d: d["items"][0].update(alert_level="other"),
                   lambda d: d.update(items="x"), lambda d: d["items"][0].pop("id"), lambda d: d["meta"].update(complete="yes")):
        data = api._request("GET", LIST)
        mutate(data)
        with pytest.raises(UnexpectedResponse):
            rm.parse_page(data)
    with pytest.raises(UnexpectedResponse):
        rm.parse_summary({"total": 1})
    with pytest.raises(UnexpectedResponse):
        rm.parse_options([])


def test_record_links_are_checked_for_the_receipt_model(env):
    base = "http://odoo.example:8080"
    url = f"{base}/web#id=5&model={RECEIPT_MODEL}&view_type=form"
    assert validate_record_link(url, 5, base, RECEIPT_MODEL) == url
    assert validate_record_link(url, 6, base, RECEIPT_MODEL) is None
    assert validate_record_link(url, 5, base) is None                    # not a purchase order link
    assert validate_record_link(url.replace("stock.picking", "res.partner"), 5, base, "res.partner") is None
    assert validate_record_link(f"{base}/web#id=5&model=purchase.order&view_type=form", 5, base) is not None


def test_parsed_rows_carry_the_delay_count_exactly_and_a_checked_link(env):
    page = api_for(Proxy(env)).list_receipts(view="all")
    by = {r.id: r for r in page.items}
    assert {i: r.delay_count for i, r in by.items()} == {101: 6, 103: 10, 104: 11, 105: 15, 106: 16, 107: 20}
    assert by[101].alert_level == "delayed" and by[104].alert_level == "highly_delayed" and by[106].alert_level == "critically_delayed"
    assert all(r.link is None or r.link.endswith(f"id={r.id}&model=stock.picking&view_type=form") for r in by.values())


# ======================================================================== the section
def test_cards_show_one_band_per_receipt(qtbot, env, make):
    s = make(env)
    qtbot.waitUntil(lambda: s.summary is not None, timeout=8000)
    text = {k: c.value_label.text() for k, c in s.cards.items()}
    assert text == {"total": "6", "delayed": "2", "highly_delayed": "2", "critically_delayed": "2"}
    titles = [c.title_label.text() for c in s.cards.values()]
    assert titles == [ds.TOTAL_TITLE_OTHER, "Delayed receipts (>5)", "Highly delayed receipts (>10)", "Critically delayed receipts (>15)"]


def test_table_columns_rows_and_missing_values(qtbot, env, make):
    s = make(env)
    assert [s.table.horizontalHeaderItem(i).text() for i in range(s.table.columnCount())] == list(ds.HEADERS)
    assert s.table.rowCount() == 6
    assert column(s.table, 1) == ["20", "16", "15", "11", "10", "6"]                 # Delay Count descending, exactly as stored
    row106 = column(s.table, 0).index("WH/IN/00106")
    assert [s.table.item(row106, c).text() for c in (3, 4, 6, 7)] == ["No supplier", ds.DASH, "No purchase order", "Not assigned"]
    assert "Critically Delayed" in s.table.item(row106, 2).text()


def test_filters_are_sent_to_the_service(qtbot, env, make):
    s = make(env)

    def apply(**changes):
        for name, data in changes.items():
            combo = getattr(s, name)
            combo.setCurrentIndex(combo.findData(data))
        before = s.proxy.count(LIST)
        s.apply_filters()
        qtbot.waitUntil(lambda: s.proxy.count(LIST) == before + 1 and not s.loading_state.isVisible(), timeout=8000)

    apply(delay_combo=10)
    assert sorted(column(s.table, 1)) == ["11", "15", "16", "20"] and s.proxy.params(LIST)[-1]["min_delay"] == "10"
    apply(delay_combo=15)
    assert sorted(column(s.table, 1)) == ["16", "20"]
    apply(delay_combo=5, level_combo="highly_delayed")
    assert sorted(column(s.table, 1)) == ["11", "15"] and s.proxy.params(LIST)[-1]["level"] == "highly_delayed"
    apply(level_combo=None, state_combo="done")
    assert column(s.table, 0) == ["WH/IN/00105"]
    apply(state_combo="open")
    assert "WH/IN/00105" not in column(s.table, 0) and "WH/IN/00107" not in column(s.table, 0)
    apply(state_combo=None)
    s.purchase_edit.setText("P004")
    s.apply_filters()
    qtbot.waitUntil(lambda: column(s.table, 0) == ["WH/IN/00101"], timeout=8000)
    s.clear_filters()
    qtbot.waitUntil(lambda: s.table.rowCount() == 4, timeout=8000)                  # back to the default: open receipts only
    assert s.purchase_edit.text() == "" and s.delay_combo.currentData() == 5 and not s.show_closed.isChecked()


def test_supplier_options_and_filter(qtbot, env, make):
    s = make(env)
    names = [s.supplier_combo.itemText(i) for i in range(s.supplier_combo.count())]
    assert names[0] == "All suppliers" and "Alpha Ltd" in names and "Beta GmbH" in names
    s.supplier_combo.setCurrentIndex(s.supplier_combo.findText("Alpha Ltd"))
    s.apply_filters()
    qtbot.waitUntil(lambda: sorted(column(s.table, 0)) == ["WH/IN/00101", "WH/IN/00103"], timeout=8000)


def test_scheduled_date_range_and_inverted_range(qtbot, env, make):
    from PySide6.QtCore import QDate
    s = make(env)
    s.date_from.setDate(QDate(2026, 12, 14))
    s.date_to.setDate(QDate(2026, 12, 1))
    before = s.proxy.count(LIST)
    s.apply_filters()
    assert s.filter_message.isVisible() and s.proxy.count(LIST) == before
    s.date_to.setDate(QDate(2026, 12, 20))
    s.apply_filters()
    qtbot.waitUntil(lambda: s.proxy.params(LIST)[-1].get("scheduled_from") == "2026-12-14", timeout=8000)


def test_sorting_by_header_and_card_click(qtbot, env, make):
    s = make(env)
    s._header_clicked(0)
    qtbot.waitUntil(lambda: column(s.table, 0) == sorted(column(s.table, 0)) and s.proxy.params(LIST)[-1]["sort"] == "number", timeout=8000)
    s._header_clicked(0)
    qtbot.waitUntil(lambda: s.proxy.params(LIST)[-1]["direction"] == "desc", timeout=8000)
    s.cards["critically_delayed"].clicked.emit()
    qtbot.waitUntil(lambda: sorted(column(s.table, 1)) == ["16", "20"], timeout=8000)
    assert s.proxy.params(LIST)[-1]["level"] == "critically_delayed"


def test_server_side_paging(qtbot, env, make, monkeypatch):
    monkeypatch.setattr(ds, "PAGE_SIZE", 4)
    s = make(env)
    assert s.table.rowCount() == 4 and s.pages == 2 and s.next_button.isEnabled() and not s.prev_button.isEnabled()
    s.next_button.click()
    qtbot.waitUntil(lambda: s.table.rowCount() == 2 and s.page == 2, timeout=8000)
    assert s.proxy.params(LIST)[-1]["page"] == "2" and s.proxy.params(LIST)[-1]["page_size"] == "4"
    assert not s.next_button.isEnabled() and s.prev_button.isEnabled()


def test_empty_error_and_expired_states(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[LIST] = lambda b: {**b, "items": [], "total": 0, "pages": 1}
    s = make(env, proxy)
    assert s.table.isHidden() and s.empty_state.isVisible()
    p2 = Proxy(env)
    p2.override[LIST] = 500
    s2 = make(env, p2)
    assert s2.list_message.isVisible() and s2.list_message.text().startswith("Error:")
    p3 = Proxy(env)
    p3.override[LIST] = 401
    s3 = make(env, p3, load=False)
    with qtbot.waitSignal(s3.session_expired, timeout=8000):
        s3.ensure_loaded()


def test_stale_list_responses_are_ignored(qtbot, env, make):
    proxy = Proxy(env)
    gate = threading.Event()
    s = make(env, proxy)
    proxy.gate[LIST] = gate
    s.level_combo.setCurrentIndex(s.level_combo.findData("delayed"))
    s.apply_filters()                                                          # held
    qtbot.wait(100)
    s._list_generation += 1                                                    # a newer request supersedes it
    gate.set()
    qtbot.wait(400)
    assert s.table.rowCount() == 6                                             # the stale (filtered) answer was not applied


def test_not_connected_section_makes_no_request(qtbot):
    s = DelayedReceiptsSection(theme.get_tokens("light"))
    qtbot.addWidget(s)
    assert s.ensure_loaded() is None and s.status_label.text() == ds.NOT_CONNECTED_TEXT and not s.apply_button.isEnabled()


def test_dark_theme_builds(qtbot, env, runner):
    s = DelayedReceiptsSection(theme.get_tokens("dark"), api_for(Proxy(env)), runner)
    qtbot.addWidget(s)
    s.apply_theme(theme.get_tokens("light"))


# ======================================================================== the detail window
def open_detail(qtbot, s, receipt_id):
    row = next(r for r in range(s.table.rowCount()) if s.table.item(r, 0).data(0x100) == receipt_id)
    s._receipt_clicked(row, 0)
    qtbot.waitUntil(lambda: s.detail_dialog is not None and s.detail_dialog.loaded, timeout=8000)
    return s.detail_dialog


def test_detail_shows_receipt_products_purchase_order_and_calculated_remaining(qtbot, env, make):
    s = make(env)
    d = open_detail(qtbot, s, 101)
    assert isinstance(d, ReceiptDetailDialog)
    v = {k: lab.text() for k, lab in d.values.items()}
    assert v["Receipt number"] == "WH/IN/00101" and v["Delay Count"].startswith("6  (Delayed")
    assert v["Supplier"] == "Alpha Ltd" and v["Responsible user"] == "Buyer Anna" and v["Receipt state"] == "Ready"
    assert v["Scheduled date (IST)"] == "2026-12-11"                           # 2026-12-10 20:00 UTC is 11 Dec in Asia/Kolkata
    rows = [[d.products_table.item(r, c).text() for c in range(5)] for r in range(d.products_table.rowCount())]
    bolt = next(r for r in rows if r[0] == "Bolt")
    assert (float(bolt[1]), bolt[2], float(bolt[3]), bolt[4]) == (10.0, ds.NOT_RECEIVED_TEXT, 10.0, "Units")      # Ready: nothing received yet
    oil = next(r for r in rows if r[0] == "Oil")
    assert oil[2] == ds.NOT_RECEIVED_TEXT and float(oil[3]) == 5.0             # Odoo's prepared Quantity (8) is not shown as received
    no_product = next(r for r in rows if r[0] == "No product")
    assert no_product[4] == "No unit"
    assert "Remaining quantity (calculated)" == d.products_table.horizontalHeaderItem(3).text()
    po = {k: lab.text() for k, lab in d.order_values.items()}
    assert po["Purchase order"] == "P004" and d.open_order_button.isVisible()


def test_detail_with_unknown_received_quantity_and_missing_purchase_order(qtbot, env, make):
    s = make(env)
    d = open_detail(qtbot, s, 104)
    rows = {d.products_table.item(r, 0).text(): [d.products_table.item(r, c).text() for c in range(5)] for r in range(d.products_table.rowCount())}
    assert rows["Washer"][2] == ds.NOT_RECEIVED_TEXT and float(rows["Washer"][3]) == 3.0     # Waiting: the whole demand remains
    d.close()
    d2 = open_detail(qtbot, s, 103)                                            # no purchase order
    assert not d2.order_values and not d2.open_order_button.isVisible()


def test_detail_purchase_order_not_in_cache_is_explained(qtbot, env, make):
    s = make(env)
    d = open_detail(qtbot, s, 107)
    assert d.order_note.isVisible() and d.order_note.text()


def test_open_in_odoo_uses_the_validated_record_link(qtbot, env, make):
    s = make(env)
    d = open_detail(qtbot, s, 101)
    assert d.open_button.text() == "Open in Odoo"
    if d.open_button.isEnabled():
        assert d.open_in_source() is True
        url = s.opened[-1]
        assert url.endswith("id=101&model=stock.picking&view_type=form") and "/web#" in url
        assert s.opened == [url]
        d.open_order_in_source()
        assert s.opened[-1].endswith("model=purchase.order&view_type=form")


def test_a_tampered_link_is_refused(qtbot, env, make):
    proxy = Proxy(env)

    def tamper(body):
        if body.get("receipt", {}).get("record_url"):
            body["receipt"]["record_url"] = "https://evil.example/web#id=101&model=stock.picking&view_type=form"
        return body
    s = make(env, proxy)
    proxy.override[DETAIL.format(101)] = tamper
    d = open_detail(qtbot, s, 101)
    assert not d.open_button.isEnabled() and d.open_in_source() is False and s.opened == []


def test_detail_failure_and_expired_session(qtbot, env, make):
    proxy = Proxy(env)
    s = make(env, proxy)
    proxy.override[DETAIL.format(101)] = 404
    row = column(s.table, 0).index("WH/IN/00101")
    s._receipt_clicked(row, 0)
    qtbot.waitUntil(lambda: s.detail_dialog.message.isVisible(), timeout=8000)
    assert "could not be opened" in s.detail_dialog.message.text() and not s.detail_dialog.open_button.isEnabled()
    proxy.override[DETAIL.format(101)] = 401
    with qtbot.waitSignal(s.session_expired, timeout=8000):
        s._receipt_clicked(row, 0)


def test_clicking_other_columns_opens_nothing(qtbot, env, make):
    s = make(env)
    s._receipt_clicked(0, 3)
    assert s.detail_dialog is None


# ======================================================================== open receipts by default, Show closed receipts
def test_the_section_opens_on_open_receipts_only_with_open_cards_and_a_hint(qtbot, env, make):
    s = make(env, closed=False)
    qtbot.waitUntil(lambda: s.summary is not None, timeout=8000)
    assert not s.show_closed.isChecked() and s.show_closed.text() == ds.SHOW_CLOSED_TEXT
    assert s.proxy.params(LIST)[-1]["view"] == "open" and s.proxy.params(SUMMARY)[-1]["view"] == "open"
    assert s.table.rowCount() == 4 and sorted(column(s.table, 0)) == ["WH/IN/00101", "WH/IN/00103", "WH/IN/00104", "WH/IN/00106"]
    assert "WH/IN/00105" not in column(s.table, 0) and "WH/IN/00107" not in column(s.table, 0)
    assert {k: c.value_label.text() for k, c in s.cards.items()} == {"total": "4", "delayed": "2", "highly_delayed": "1", "critically_delayed": "1"}
    assert s.cards["total"].title_label.text() == "Total open delayed receipts"
    assert "1 completed" in s.closed_hint.text() and "1 cancelled" in s.closed_hint.text() and ds.SHOW_CLOSED_TEXT in s.closed_hint.text()
    choices = [s.state_combo.itemText(i) for i in range(s.state_combo.count())]
    assert choices == ["All open receipts", "Ready", "Waiting", "Waiting Another Operation"]               # no closed states yet


def test_turning_on_show_closed_adds_done_and_cancelled_and_recalculates_the_cards(qtbot, env, make):
    s = make(env, closed=False)
    qtbot.waitUntil(lambda: s.summary is not None, timeout=8000)
    s.show_closed.setChecked(True)
    qtbot.waitUntil(lambda: s.table.rowCount() == 6 and s.summary.view == "all", timeout=8000)
    assert s.proxy.params(LIST)[-1]["view"] == "all" and s.proxy.params(SUMMARY)[-1]["view"] == "all"
    assert {k: c.value_label.text() for k, c in s.cards.items()} == {"total": "6", "delayed": "2", "highly_delayed": "2", "critically_delayed": "2"}
    assert s.cards["total"].title_label.text() == ds.TOTAL_TITLE_OTHER
    states = {column(s.table, 0)[r]: s.table.item(r, 5).text() for r in range(6)}
    assert states["WH/IN/00105"] == "Done (completed)" and states["WH/IN/00107"] == "Cancelled (cancelled)" and states["WH/IN/00101"] == "Ready"
    choices = [s.state_combo.itemText(i) for i in range(s.state_combo.count())]
    assert "Done (completed)" in choices and "Cancelled" in choices and "Open receipts" in choices
    s.show_closed.setChecked(False)                                                                     # and back to the default
    qtbot.waitUntil(lambda: s.table.rowCount() == 4 and s.summary.view == "open", timeout=8000)
    assert s.state_combo.count() == 4 and s.cards["total"].value_label.text() == "4"


def test_state_filter_recalculates_the_cards_and_pagination_stays_consistent(qtbot, env, make, monkeypatch):
    s = make(env)
    s.state_combo.setCurrentIndex(s.state_combo.findData("done"))
    s.apply_filters()
    qtbot.waitUntil(lambda: s.table.rowCount() == 1 and s.summary.state == "done", timeout=8000)
    assert s.cards["total"].value_label.text() == "1" and s.cards["highly_delayed"].value_label.text() == "1"
    assert s.proxy.params(SUMMARY)[-1]["state"] == "done"
    monkeypatch.setattr(ds, "PAGE_SIZE", 3)
    s.state_combo.setCurrentIndex(0)
    s.apply_filters()
    qtbot.waitUntil(lambda: s.table.rowCount() == 3 and s.pages == 2 and s.summary.state is None, timeout=8000)
    assert s.page_label.text() == "Page 1 of 2  |  6 receipt(s)" and s.cards["total"].value_label.text() == "6"


def test_an_empty_open_view_points_to_the_closed_switch(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[LIST] = lambda b: {**b, "items": [], "total": 0, "pages": 1}
    s = make(env, proxy, closed=False)
    assert s.empty_state.isVisible() and ds.SHOW_CLOSED_TEXT in s.empty_state.text_label.text()


def test_closed_receipts_are_visually_distinct_and_the_detail_names_the_group(qtbot, env, make):
    s = make(env)
    row = column(s.table, 0).index("WH/IN/00105")
    open_row = column(s.table, 0).index("WH/IN/00101")
    assert s.table.item(row, 5).foreground().color() != s.table.item(open_row, 5).foreground().color()
    d = open_detail(qtbot, s, 105)
    assert d.values["Receipt state"].text() == "Done (completed)"
    rows = {d.products_table.item(r, 0).text(): [d.products_table.item(r, c).text() for c in range(5)] for r in range(d.products_table.rowCount())}
    assert rows["Bolt"][1:4] == ["10", "4", "6"] and float(rows["Oil"][3]) == 0.0                   # a Done receipt shows the real quantity
    assert rows["Washer"][2] == ds.DASH and rows["Washer"][3] == ds.DASH                            # unknown stays unknown, never 0
    assert rows["Gasket"][1] == ds.DASH and rows["Gasket"][3] == ds.DASH


def test_parsers_reject_an_unknown_view_group_or_received_status(env):
    api = api_for(Proxy(env))
    for bad in ({"view": "x"}, {"all_groups": {"open": 1}}):
        data = api._request("GET", SUMMARY)
        data.update(bad)
        with pytest.raises(UnexpectedResponse):
            rm.parse_summary(data)
    data = api._request("GET", LIST)
    data["items"][0]["state_group"] = "x"
    with pytest.raises(UnexpectedResponse):
        rm.parse_page(data)
    data = api._request("GET", DETAIL.format(101))
    data["products"][0]["received_status"] = "x"
    with pytest.raises(UnexpectedResponse):
        rm.parse_detail(data)


# ======================================================================== source rules
def test_new_desktop_modules_are_read_only_and_have_no_hardcoded_colours():
    for rel in ("desktop/ui/delayed_receipts_section.py", "desktop/api/receipt_models.py"):
        src = (ROOT / rel).read_text()
        assert not re.findall(r"#[0-9a-fA-F]{3,8}\b", src), rel
        for banned in ("httpx", "sqlite", "psycopg", "os.environ", "subprocess", "QSettings", "logging", "xmlrpc", "from app", ".post(",
                       ".put(", ".patch(", ".delete(", "mail.message"):
            assert banned not in src, (rel, banned)
    ui = (ROOT / "desktop/ui/delayed_receipts_section.py").read_text()
    assert set(re.findall(r"api\.(\w+)\(", ui)) == {"get_receipt", "get_receipt_summary", "list_receipts"}
    assert set(re.findall(r"_api\.(\w+)", ui)) == {"get_receipt_options", "get_receipt_summary", "list_receipts"}
    client = (ROOT / "desktop/api/client.py").read_text()
    part = client[client.index("delayed goods receipts (read-only"):client.index("purchase intelligence (read-only")]
    assert part.count('self._request("GET"') == 5 and "POST" not in part and "PUT" not in part and "DELETE" not in part
    assert "delayed_count" not in ui                                           # the field name stays on the server; nothing is derived here
