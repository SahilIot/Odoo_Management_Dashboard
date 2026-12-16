"""Stage B desktop tests: the Purchase dashboard page, link validation and browser opening (mocked). Offscreen Qt;
the backend is either a mocked HTTP transport with synthetic JSON or the real app on in-memory SQLite. No Odoo, no network."""
import copy
import json
import re
import threading
from pathlib import Path

import httpx
import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QPushButton

from desktop.api import errors
from desktop.api.client import ApiClient
from desktop.api.purchase_models import (LINK_UNAVAILABLE_TEXT, parse_listing, parse_options, parse_summary, parse_sync_status,
                                         validate_record_link)
from desktop.ui import purchase_page
from desktop.ui.purchase_intelligence_page import PurchaseIntelligencePage
from desktop.ui.purchase_page import (ANY_DATE, EMPTY_FILTERED, EMPTY_NO_DATA, HEADERS, LINK_COLUMN, LINK_LABEL, NO_LINK_BASE_TEXT,
                                      PurchaseDashboardPage, format_amount, format_when)
from desktop.workers import TaskRunner
from tests.desktop.conftest import BASE, mock_client
from tests.desktop.test_gui import all_text, select, sign_in, make_controller  # noqa: F401  (fixtures are reused)

ROOT = Path(__file__).resolve().parents[2]
WEB = "https://odoo.example.test"


def url(rid, base=WEB):
    return f"{base}/web#id={rid}&model=purchase.order&view_type=form"


def api_row(rid, number, state="purchase", label="Purchase Order", group="confirmed", supplier=("Alpha Ltd", 10), user=("Buyer Anna", 5),
            amount="1234.50", currency=("USD", 2), base=WEB, **over):
    row = {"id": rid, "number": number, "supplier": {"id": supplier[1], "name": supplier[0]} if supplier else None,
           "order_date": "2026-12-01T08:30:00Z", "expected_arrival": "2026-12-08T08:00:00Z",
           "responsible": {"id": user[1], "name": user[0]} if user else None, "unassigned": user is None, "state": state,
           "state_label": label, "group": group, "is_open": state not in ("done", "cancel"), "amount_total": amount,
           "currency": {"id": currency[1], "name": currency[0]} if currency else None, "last_updated": "2026-12-14T09:00:00Z",
           "record_url": url(rid, base) if base else None}
    row.update(over)
    return row


def listing(items, *, total=None, page=1, pages=1, base=WEB, message=None):
    return {"items": items, "total": len(items) if total is None else total, "page": page, "page_size": 25, "pages": pages,
            "link": {"configured": base is not None, "base": base, "message": message}}


SUMMARY = {"total": 9, "draft": 2, "pending_approval": 1, "confirmed": 4, "cancelled": 1, "other": 0, "open": 7, "closed": 2, "unassigned": 2,
           "confirmed_value_by_currency": [{"currency_id": 1, "currency": "EUR", "confirmed_orders": 1, "confirmed_total": "1000.10"},
                                           {"currency_id": 2, "currency": "USD", "confirmed_orders": 3, "confirmed_total": "1550300.30"}],
           "data_as_of": "2026-12-14T10:00:00Z", "link": {"configured": True, "base": WEB, "message": None}}
OPTIONS = {"suppliers": [{"id": 10, "name": "Alpha Ltd"}, {"id": 11, "name": "Beta GmbH"}], "users": [{"id": 5, "name": "Buyer Anna"}]}
ITEMS = [api_row(4, "P004", amount="1000.10", currency=("EUR", 1)), api_row(5, "P005", user=None), api_row(2, "P002", "sent", "RFQ Sent", "draft")]


SYNC_OK = {"state": "success", "stale_after_seconds": 3600,
           "latest_attempt": {"status": "success", "mode": "full", "started_at": "2026-12-14T10:10:00Z",
                              "finished_at": "2026-12-14T10:15:00Z", "records_seen": 20308, "error_code": None},
           "last_success": {"mode": "full", "started_at": "2026-12-14T10:10:00Z", "finished_at": "2026-12-14T10:15:00Z",
                            "records_seen": 20308}}


def sync_status(state, *, success=True, code=None):
    attempt = {"status": "running" if state == "interrupted" else state, "mode": "full", "started_at": "2026-12-15T08:00:00Z",
               "finished_at": None if state in ("running", "interrupted") else "2026-12-15T08:05:00Z", "records_seen": 5,
               "error_code": code}
    return {"state": state, "stale_after_seconds": 3600, "latest_attempt": None if state == "never_synced" else attempt,
            "last_success": SYNC_OK["last_success"] if success else None}


class Fake:
    """A mocked backend: canned JSON per path, every purchase request recorded."""

    def __init__(self, **responses):
        self.responses = {"/purchases/summary": SUMMARY, "/purchases/options": OPTIONS, "/purchases": listing(ITEMS),
                          "/purchases/sync-status": SYNC_OK}
        self.responses.update(responses)
        self.requests = []
        self.methods = []
        self.gate = None

    def __call__(self, request):
        path = request.url.path
        if path == "/auth/login":
            return httpx.Response(200, json={"access_token": "T.O.K", "token_type": "bearer", "expires_in": 900})
        self.requests.append((path, dict(request.url.params)))
        self.methods.append(request.method)
        if self.gate is not None and path == "/purchases":
            self.gate.wait(5)
        value = self.responses[path]
        if isinstance(value, int):
            return httpx.Response(value, json={"detail": "x"})
        if callable(value):
            return value(request)
        return httpx.Response(200, json=value)

    def list_params(self):
        return [p for path, p in self.requests if path == "/purchases"]


@pytest.fixture
def runner(qtbot):
    r = TaskRunner()
    yield r
    r.shutdown()


@pytest.fixture
def opened():
    return []


@pytest.fixture
def make_page(qtbot, runner, opened):
    def factory(fake=None, opener=None):
        fake = fake or Fake()
        api = ApiClient(BASE, http_client=mock_client(fake))
        api.login("someone", "pw")
        page = PurchaseDashboardPage(api, runner, opener=opener or (lambda u: opened.append(u) or True))
        qtbot.addWidget(page)
        page.fake = fake
        return page

    return factory


def load(qtbot, page):
    page.ensure_loaded()
    qtbot.waitUntil(lambda: page.loaded and page.progress.isHidden(), timeout=8000)
    return page


def cell(page, r, c):
    return page.table.item(r, c).text()


def link_button(page, r):
    return page.table.cellWidget(r, LINK_COLUMN)


# ---- link validation (pure) -----------------------------------------------------------------------------------------------
def test_a_correct_link_is_accepted():
    assert validate_record_link(url(7), 7, WEB) == url(7)
    assert validate_record_link("http://192.168.1.4:8080/web#id=7&model=purchase.order&view_type=form", 7, "http://192.168.1.4:8080") is not None
    assert validate_record_link(url(7), 7, WEB + "/") is not None


@pytest.mark.parametrize("bad,rid", [
    ("https://evil.example/web#id=7&model=purchase.order&view_type=form", 7),                   # other host
    ("https://odoo.example.test.evil.example/web#id=7&model=purchase.order&view_type=form", 7),
    ("https://odoo.example.test:8443/web#id=7&model=purchase.order&view_type=form", 7),           # other port
    ("http://odoo.example.test/web#id=7&model=purchase.order&view_type=form", 7),                 # other scheme
    ("https://odoo.example.test/web#id=8&model=purchase.order&view_type=form", 7),                # other record
    ("https://odoo.example.test/web#id=7&model=res.partner&view_type=form", 7),                   # other model
    ("https://odoo.example.test/web#id=7&model=purchase.order&view_type=list", 7),
    ("https://odoo.example.test/web#id=7&model=purchase.order&view_type=form&x=1", 7),
    ("https://odoo.example.test/web#model=purchase.order&id=7&view_type=form", 7),                # not the exact pattern
    ("https://odoo.example.test/web?next=http://evil.example#id=7&model=purchase.order&view_type=form", 7),
    ("https://odoo.example.test/odoo/purchase.order/7", 7), ("https://odoo.example.test", 7), ("https://odoo.example.test/web", 7),
    ("https://odoo.example.test/web/login#id=7&model=purchase.order&view_type=form", 7),
    ("https://user@odoo.example.test/web#id=7&model=purchase.order&view_type=form", 7),
    ("https://odoo.example.test@evil.example/web#id=7&model=purchase.order&view_type=form", 7),
    ("javascript:alert(1)", 7), ("data:text/html,x", 7), ("file:///etc/passwd", 7), ("//odoo.example.test/web#id=7&model=purchase.order&view_type=form", 7),
    ("https://odoo.example.test/web#id=7&model=purchase.order&view_type=form ", 7), (" https://odoo.example.test/web#id=7&model=purchase.order&view_type=form", 7),
    ("https://odoo.example.test/web#id=7&model=purchase.order&view_type=form\n", 7), ("", 7), (None, 7), (5, 7), (b"x", 7),
    ("https://odoo.example.test/web#id=0&model=purchase.order&view_type=form", 0), ("https://odoo.example.test/web#id=-1&model=purchase.order&view_type=form", -1),
    ("https://odoo.example.test/web#id=True&model=purchase.order&view_type=form", True)])
def test_every_other_link_is_rejected(bad, rid):
    assert validate_record_link(bad, rid, WEB) is None


@pytest.mark.parametrize("base", [None, "", "javascript:x", "ftp://odoo.example.test", "https://odoo.example.test/path", "https://u:p@odoo.example.test", 5])
def test_a_missing_or_unusable_base_rejects_the_link(base):
    assert validate_record_link(url(7), 7, base) is None


def test_the_link_is_checked_against_the_base_the_backend_reports_not_against_itself():
    assert validate_record_link(url(7, "https://evil.example"), 7, WEB) is None


# ---- response parsing -----------------------------------------------------------------------------------------------------
def test_parsing_good_payloads():
    assert parse_summary(SUMMARY).total == 9 and parse_summary(SUMMARY).confirmed_value[1].confirmed_total == "1550300.30"
    assert parse_options(OPTIONS).suppliers[0] == (10, "Alpha Ltd")
    page = parse_listing(listing(ITEMS))
    assert [r.id for r in page.items] == [4, 5, 2] and page.items[0].link == url(4) and page.items[1].unassigned


@pytest.mark.parametrize("mutate", [lambda d: d.pop("total"), lambda d: d.update(total="9"), lambda d: d.update(total=True), lambda d: d.update(total=-1),
                                    lambda d: d.update(confirmed_value_by_currency="x"), lambda d: d.pop("link"), lambda d: d.update(link=[])])
def test_a_malformed_summary_is_an_unexpected_response(mutate):
    data = copy.deepcopy(SUMMARY)
    mutate(data)
    with pytest.raises(errors.UnexpectedResponse):
        parse_summary(data)


@pytest.mark.parametrize("mutate", [lambda d: d.update(items="x"), lambda d: d["items"][0].update(id=0), lambda d: d["items"][0].update(id=True),
                                    lambda d: d["items"][0].update(supplier={"id": "x", "name": "n"}), lambda d: d["items"][0].pop("state_label"),
                                    lambda d: d["items"][0].update(unassigned="no"), lambda d: d.update(pages=-1), lambda d: d.update(items=[1])])
def test_a_malformed_listing_is_an_unexpected_response(mutate):
    data = listing(copy.deepcopy(ITEMS))
    mutate(data)
    with pytest.raises(errors.UnexpectedResponse):
        parse_listing(data)


def test_a_tampered_url_in_the_payload_is_dropped_not_trusted():
    items = [api_row(4, "P004", record_url="https://evil.example/web#id=4&model=purchase.order&view_type=form"),
             api_row(5, "P005", record_url="javascript:alert(1)"), api_row(6, "P006", record_url=url(99)), api_row(7, "P007", record_url=None)]
    assert [r.link for r in parse_listing(listing(items)).items] == [None, None, None, None]


# ---- formatting -----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("value,expected", [("1234.50", "1,234.50"), ("0.05", "0.05"), ("1550300.30", "1,550,300.30"), ("-12.5", "-12.50"), ("7", "7.00"),
                                            (None, "-"), ("abc", "-"), ("NaN", "-"), ("Infinity", "-")])
def test_amount_formatting(value, expected):
    assert format_amount(value) == expected


def test_date_formatting_shows_local_time_and_dashes_for_missing_values():
    assert re.fullmatch(r"2026-12-0[1-2] \d\d:\d\d", format_when("2026-12-01T08:30:00Z"))
    assert re.fullmatch(r"2026-12-0[1-2]", format_when("2026-12-01T08:30:00Z", with_time=False))
    assert format_when(None) == "-" and format_when("") == "-" and format_when("garbage") == "-"


# ---- the page -------------------------------------------------------------------------------------------------------------
def test_summary_cards_show_the_seven_requested_counts(qtbot, make_page):
    page = load(qtbot, make_page())
    shown = {k: label.text() for k, label in page.card_values.items()}
    assert shown == {"total": "9", "draft": "2", "pending_approval": "1", "confirmed": "4", "cancelled": "1", "open": "7", "unassigned": "2"}
    text = all_text(page)
    for title in ("Total Purchase Orders", "Draft", "Pending approval", "Confirmed", "Cancelled", "Open orders", "Unassigned orders"):
        assert title in text


def test_confirmed_value_is_shown_per_currency_and_not_added_together(qtbot, make_page):
    page = load(qtbot, make_page())
    text = page.confirmed_value.text()
    assert "1,000.10 EUR (1)" in text and "1,550,300.30 USD (3)" in text and "never converted" in text
    assert "1,551,300" not in text


def test_the_table_has_the_ten_requested_columns_and_is_read_only(qtbot, make_page):
    page = load(qtbot, make_page())
    assert list(HEADERS) == ["Purchase Order", "Supplier", "Order date", "Expected arrival", "Responsible user", "Status", "Total amount",
                             "Currency", "Last updated", "Open in Odoo"]
    assert [page.table.horizontalHeaderItem(c).text() for c in range(10)] == list(HEADERS)
    assert page.table.editTriggers() == page.table.EditTrigger.NoEditTriggers
    assert page.table.rowCount() == 3


def test_rows_show_formatted_values_and_separate_currencies(qtbot, make_page):
    page = load(qtbot, make_page())
    assert [cell(page, 0, c) for c in (0, 1, 4, 5, 6, 7)] == ["P004", "Alpha Ltd", "Buyer Anna", "Purchase Order", "1,000.10", "EUR"]
    assert cell(page, 1, 7) == "USD" and cell(page, 1, 6) == "1,234.50"
    assert re.fullmatch(r"2026-12-0[1-2] \d\d:\d\d", cell(page, 0, 2)) and re.fullmatch(r"2026-12-(07|08|09) \d\d:\d\d", cell(page, 0, 3))
    assert page.table.item(0, 6).textAlignment() & Qt.AlignRight


def test_unassigned_orders_are_included_and_clearly_flagged(qtbot, make_page):
    page = load(qtbot, make_page())
    assert cell(page, 1, 4) == "Unassigned"
    item = page.table.item(1, 4)
    assert item.font().italic() and item.font().bold() and "No responsible user" in item.toolTip()
    assert not page.table.item(0, 4).font().italic()


def test_freshness_line(qtbot, make_page):
    page = load(qtbot, make_page())
    assert page.freshness.text().startswith("Data synchronised: 2026-12-1")


# ---- Open in Odoo ---------------------------------------------------------------------------------------------------------
def test_each_row_has_an_open_in_odoo_button_that_opens_exactly_that_record(qtbot, make_page, opened):
    page = load(qtbot, make_page())
    for r, rid in enumerate((4, 5, 2)):
        button = link_button(page, r)
        assert button.text() == LINK_LABEL == "Open in Odoo ↗" and button.isEnabled()
        button.click()
        assert opened[-1] == url(rid)
    assert opened == [url(4), url(5), url(2)]


def test_nothing_opens_without_a_click(qtbot, make_page, opened):
    load(qtbot, make_page())
    assert opened == []


def test_a_row_without_a_link_disables_the_button_with_an_explanation_and_never_opens_anything(qtbot, make_page, opened):
    fake = Fake(**{"/purchases": listing([api_row(4, "P004", base=None)], base=None, message="The Odoo web address is not configured (set DASHBOARD_ODOO_WEB_URL), so links are disabled.")})
    page = load(qtbot, make_page(fake))
    button = link_button(page, 0)
    assert not button.isEnabled() and "not configured" in button.toolTip() and "DASHBOARD_ODOO_WEB_URL" in button.toolTip()
    button.click()
    assert opened == []
    assert NO_LINK_BASE_TEXT in page.status.text() or "links are disabled" in page.status.text() or page.status.text() == NO_LINK_BASE_TEXT


def test_when_the_backend_reports_no_base_the_user_is_told_why(qtbot, make_page):
    fake = Fake(**{"/purchases": listing([api_row(4, "P004", base=None)], base=None)})
    page = load(qtbot, make_page(fake))
    assert page.status.text() == NO_LINK_BASE_TEXT
    assert "not configured" in link_button(page, 0).toolTip()


@pytest.mark.parametrize("hostile", ["https://evil.example/web#id=4&model=purchase.order&view_type=form", "javascript:alert(1)",
                                     url(5), url(4, "http://odoo.example.test"), "file:///etc/passwd", url(4) + "&x=1"])
def test_a_hostile_or_mismatched_link_from_the_server_is_never_opened(qtbot, make_page, opened, hostile):
    fake = Fake(**{"/purchases": listing([api_row(4, "P004", record_url=hostile)])})
    page = load(qtbot, make_page(fake))
    button = link_button(page, 0)
    assert not button.isEnabled() and LINK_UNAVAILABLE_TEXT in button.toolTip()
    button.click()
    assert opened == []


def test_open_link_revalidates_at_click_time(qtbot, make_page, opened):
    page = load(qtbot, make_page())
    assert page.open_link(4, "https://evil.example/web#id=4&model=purchase.order&view_type=form") is False
    assert page.open_link(4, url(5)) is False
    assert page.open_link(0, url(0)) is False
    assert opened == [] and "not opened" in page.status.text()
    assert page.open_link(4, url(4)) is True and opened == [url(4)]


def test_the_default_opener_uses_the_users_default_browser_through_qt(monkeypatch):
    calls = []
    monkeypatch.setattr(purchase_page.QDesktopServices, "openUrl", lambda q: calls.append(q.toString()) or True)
    assert purchase_page.default_opener(url(4)) is True
    assert calls == [url(4)]


def test_the_page_uses_the_default_browser_opener_when_none_is_injected(qtbot, runner, monkeypatch):
    calls = []
    monkeypatch.setattr(purchase_page.QDesktopServices, "openUrl", lambda q: calls.append(q.toString()) or True)
    api = ApiClient(BASE, http_client=mock_client(Fake()))
    api.login("someone", "pw")
    page = PurchaseDashboardPage(api, runner)
    qtbot.addWidget(page)
    load(qtbot, page)
    link_button(page, 0).click()
    assert calls == [url(4)]


def test_a_link_without_a_configured_web_address_never_falls_back_to_the_start_page(qtbot, make_page, opened):
    fake = Fake(**{"/purchases": listing([api_row(4, "P004", base=None)], base=None)})
    page = load(qtbot, make_page(fake))
    assert page.open_link(4, WEB) is False and page.open_link(4, WEB + "/web") is False and opened == []


# ---- filters, search, pagination ------------------------------------------------------------------------------------------
def test_the_initial_request_has_no_filters_and_the_first_page(qtbot, make_page):
    page = load(qtbot, make_page())
    assert page.fake.list_params()[-1] == {"page": "1", "page_size": "25", "date_field": "order"}


def test_search_sends_the_trimmed_term_and_resets_to_page_one(qtbot, make_page):
    page = load(qtbot, make_page())
    page.page_number = 3
    page.search_edit.setText("  P004  ")
    page.apply_button.click()
    qtbot.waitUntil(lambda: len(page.fake.list_params()) == 2 and page.progress.isHidden(), timeout=8000)
    assert page.fake.list_params()[-1]["search"] == "P004" and page.fake.list_params()[-1]["page"] == "1"


def test_search_field_is_length_limited(qtbot, make_page):
    page = make_page()
    page.search_edit.setText("x" * 200)
    assert len(page.search_edit.text()) == 64


def test_all_filters_are_sent_together(qtbot, make_page):
    page = load(qtbot, make_page())
    page.status_combo.setCurrentIndex(page.status_combo.findData("open"))
    page.supplier_combo.setCurrentIndex(page.supplier_combo.findData(11))
    page.user_combo.setCurrentIndex(page.user_combo.findData(5))
    page.date_field_combo.setCurrentIndex(page.date_field_combo.findData("expected"))
    page.date_from.setDate(QDate(2026, 12, 1))
    page.date_to.setDate(QDate(2026, 12, 31))
    page.apply_button.click()
    qtbot.waitUntil(lambda: len(page.fake.list_params()) == 2 and page.progress.isHidden(), timeout=8000)
    assert page.fake.list_params()[-1] == {"page": "1", "page_size": "25", "date_field": "expected", "group": "open", "supplier_id": "11",
                                           "user_id": "5", "date_from": "2026-12-01", "date_to": "2026-12-31"}


def test_the_unassigned_choice_sends_the_unassigned_flag_not_a_user_id(qtbot, make_page):
    page = load(qtbot, make_page())
    page.user_combo.setCurrentIndex(page.user_combo.findData("unassigned"))
    page.apply_button.click()
    qtbot.waitUntil(lambda: len(page.fake.list_params()) == 2 and page.progress.isHidden(), timeout=8000)
    sent = page.fake.list_params()[-1]
    assert sent["unassigned"] == "true" and "user_id" not in sent


def test_filter_lists_come_from_the_backend_options(qtbot, make_page):
    page = load(qtbot, make_page())
    assert [page.supplier_combo.itemText(i) for i in range(page.supplier_combo.count())] == ["All suppliers", "Alpha Ltd", "Beta GmbH"]
    assert [page.user_combo.itemText(i) for i in range(page.user_combo.count())] == ["All responsible users", "Unassigned", "Buyer Anna"]
    assert [page.status_combo.itemText(i) for i in range(page.status_combo.count())] == ["All statuses", "Draft", "Pending approval", "Confirmed",
                                                                                          "Cancelled", "Open", "Closed"]


def test_an_inverted_date_range_is_not_sent(qtbot, make_page):
    page = load(qtbot, make_page())
    page.date_from.setDate(QDate(2026, 12, 20))
    page.date_to.setDate(QDate(2026, 12, 1))
    page.apply_button.click()
    assert len(page.fake.list_params()) == 1 and "must not be after" in page.status.text()


def test_clear_resets_every_filter_and_reloads(qtbot, make_page):
    page = load(qtbot, make_page())
    page.search_edit.setText("P1")
    page.status_combo.setCurrentIndex(2)
    page.date_from.setDate(QDate(2026, 12, 1))
    page.clear_button.click()
    qtbot.waitUntil(lambda: len(page.fake.list_params()) == 2 and page.progress.isHidden(), timeout=8000)
    assert page.fake.list_params()[-1] == {"page": "1", "page_size": "25", "date_field": "order"}
    assert page.search_edit.text() == "" and page.status_combo.currentIndex() == 0 and page.date_from.date() == ANY_DATE


def test_pagination_buttons_and_page_parameter(qtbot, make_page):
    fake = Fake(**{"/purchases": lambda req: httpx.Response(200, json=listing(ITEMS, total=60, page=int(req.url.params["page"]), pages=3))})
    page = load(qtbot, make_page(fake))
    assert page.page_label.text() == "Page 1 of 3  |  60 order(s)" and not page.prev_button.isEnabled() and page.next_button.isEnabled()
    page.next_button.click()
    qtbot.waitUntil(lambda: page.page_label.text().startswith("Page 2"), timeout=8000)
    assert page.prev_button.isEnabled() and page.next_button.isEnabled()
    page.next_button.click()
    qtbot.waitUntil(lambda: page.page_label.text().startswith("Page 3"), timeout=8000)
    assert not page.next_button.isEnabled() and fake.list_params()[-1]["page"] == "3"
    page.prev_button.click()
    qtbot.waitUntil(lambda: page.page_label.text().startswith("Page 2"), timeout=8000)
    assert fake.list_params()[-1]["page"] == "2"


# ---- loading, empty, error states -----------------------------------------------------------------------------------------
def test_loading_state_shows_progress_and_disables_actions_until_the_answer_arrives(qtbot, make_page):
    fake = Fake()
    fake.gate = threading.Event()
    page = make_page(fake)
    page.ensure_loaded()
    assert not page.progress.isHidden() and page.status.text().startswith("Loading") and not page.refresh_button.isEnabled()
    assert not page.next_button.isEnabled() and not page.apply_button.isEnabled()
    fake.gate.set()
    qtbot.waitUntil(lambda: page.loaded and page.progress.isHidden(), timeout=8000)
    assert page.refresh_button.isEnabled() and page.table.rowCount() == 3


def test_empty_state_without_data_and_with_filters(qtbot, make_page):
    page = load(qtbot, make_page(Fake(**{"/purchases": listing([], total=0, pages=0)})))
    assert page.status.text() == EMPTY_NO_DATA and page.table.rowCount() == 0
    page.search_edit.setText("zzz")
    page.apply_button.click()
    qtbot.waitUntil(lambda: page.status.text() == EMPTY_FILTERED, timeout=8000)


@pytest.mark.parametrize("status,needle", [(503, "unavailable"), (403, "permission"), (422, "not accepted")])
def test_error_state_shows_a_fixed_message_and_clears_stale_rows(qtbot, make_page, status, needle):
    fake = Fake()
    page = load(qtbot, make_page(fake))
    assert page.table.rowCount() == 3
    fake.responses["/purchases"] = status
    page.search_edit.setText("x")
    page.apply_button.click()
    qtbot.waitUntil(lambda: page.status.text().startswith("Error:"), timeout=8000)
    assert needle in page.status.text() and page.table.rowCount() == 0 and page.progress.isHidden()
    assert "detail" not in page.status.text() and '"x"' not in page.status.text()
    assert page.refresh_button.isEnabled()


def test_a_dead_session_signals_expiry(qtbot, make_page):
    page = make_page(Fake(**{"/purchases/summary": 401}))
    with qtbot.waitSignal(page.session_expired, timeout=8000):
        page.ensure_loaded()


def test_an_unexpected_payload_shows_an_error_not_a_crash(qtbot, make_page):
    page = make_page(Fake(**{"/purchases": {"items": "nope"}}))
    page.ensure_loaded()
    qtbot.waitUntil(lambda: page.status.text().startswith("Error:"), timeout=8000)
    assert "unexpected" in page.status.text() and page.table.rowCount() == 0


def test_a_stale_answer_after_invalidation_is_ignored(qtbot, make_page):
    fake = Fake()
    fake.gate = threading.Event()
    page = make_page(fake)
    page.ensure_loaded()
    page.invalidate()
    fake.gate.set()
    qtbot.wait(300)
    assert page.table.rowCount() == 0 and not page.loaded


def test_text_from_the_backend_is_never_rendered_as_markup(qtbot, make_page):
    page = load(qtbot, make_page(Fake(**{"/purchases": listing([api_row(4, "<b>P004</b>", supplier=("<img src=x>", 10))])})))
    assert cell(page, 0, 0) == "<b>P004</b>" and cell(page, 0, 1) == "<img src=x>"
    for label in page.findChildren(type(page.status)):
        assert label.textFormat() == Qt.PlainText


# ---- read-only and secrets ------------------------------------------------------------------------------------------------
def test_the_page_only_ever_sends_get_requests_to_purchase_endpoints(qtbot, make_page):
    page = load(qtbot, make_page())
    page.search_edit.setText("P")
    page.apply_button.click()
    qtbot.waitUntil(lambda: page.progress.isHidden() and len(page.fake.requests) == 5, timeout=8000)
    page.refresh_button.click()
    qtbot.waitUntil(lambda: page.progress.isHidden() and len(page.fake.requests) == 9, timeout=8000)
    assert set(page.fake.methods) == {"GET"}
    assert {p for p, _ in page.fake.requests} == {"/purchases/summary", "/purchases/options", "/purchases", "/purchases/sync-status"}


def test_the_page_has_no_edit_or_write_controls(qtbot, make_page):
    page = load(qtbot, make_page())
    names = {b.text() for b in page.findChildren(QPushButton) if not b.text().startswith("Open in Odoo")}
    assert names <= {"Apply filters", "Clear", "Refresh", "Previous", "Next"}


def test_the_token_never_appears_on_the_page(qtbot, make_page):
    page = load(qtbot, make_page())
    assert "T.O.K" not in all_text(page) and "T.O.K" not in repr(page._api)


def test_purchase_sources_hold_no_credentials_or_direct_odoo_access():
    for rel in ("desktop/ui/purchase_page.py", "desktop/api/purchase_models.py"):
        code = re.sub(r'"""[\s\S]*?"""', "", (ROOT / rel).read_text()).lower()
        for banned in ("password", "api_key", "apikey", "xmlrpc", "serverproxy", "psycopg", "sqlalchemy", "environ", "getenv", "token",
                       "192.168", "odoo.example", "search_read", "execute_kw", "subprocess", "qsettings", "requests.", "socket"):
            assert banned not in code, (rel, banned)
        assert not re.search(r"^\s*(from|import)\s+app(\.|\s|$)", code, re.M)


def test_no_odoo_address_is_hard_coded_in_the_desktop_package():
    for path in (ROOT / "desktop").rglob("*.py"):
        text = path.read_text()
        assert "192.168" not in text and "8080" not in text and "odoo.example" not in text, path


# ---- navigation and the real backend --------------------------------------------------------------------------------------
@pytest.fixture
def stage7a(monkeypatch):
    """Stage 7A fallback variant: these tests keep proving the data path (real backend, existing read-only routes) end to end."""
    from desktop.ui import main_window
    monkeypatch.setattr(main_window, "PURCHASE_PAGE_VARIANT", "stage7a")


def test_the_purchase_section_shows_the_real_page_for_management_and_purchase_users(qtbot, make_controller, backend, creds, stage7a):
    w = sign_in(qtbot, make_controller(backend.client), creds["management"])
    page = select(w, "Purchase")
    assert isinstance(page, PurchaseIntelligencePage)               # Stage 7A: the single-page view (the orders table returns in 7C)
    qtbot.waitUntil(lambda: page.loaded and page.progress.isHidden(), timeout=8000)
    assert page.cards["total"][0].text() == "2"                     # the two synthetic orders, through the real API
    assert [type(select(w, t)).__name__ for t in ("Project", "Quality")] == ["PendingPage", "PendingPage"]


def test_a_purchase_department_user_gets_the_page_and_other_departments_do_not_see_the_section(qtbot, make_controller, backend, creds, stage7a):
    w = sign_in(qtbot, make_controller(backend.client), creds["purchase"])
    assert w.section_titles() == ["Dashboard", "Purchase"]
    page = select(w, "Purchase")
    assert isinstance(page, PurchaseIntelligencePage)
    qtbot.waitUntil(lambda: page.loaded and page.progress.isHidden(), timeout=8000)
    assert page.cards["total"][0].text() == "2"


def test_the_backend_denial_for_another_department_is_shown_as_a_permission_error(qtbot, backend, creds, runner):
    api = ApiClient(BASE, http_client=backend.client)
    api.login(*creds["quality"])
    page = PurchaseDashboardPage(api, runner)
    qtbot.addWidget(page)
    page.ensure_loaded()
    qtbot.waitUntil(lambda: page.status.text().startswith("Error:") and page.progress.isHidden(), timeout=8000)
    assert "permission" in page.status.text() and page.table.rowCount() == 0
    assert any(r.event_type == "access_denied" for r in backend.audit())


def test_end_to_end_links_from_the_real_backend_point_at_the_right_records(qtbot, runner, fast_hasher):
    from tests.purchase_support import PurchaseEnv
    env = PurchaseEnv(web_base="https://odoo.example.test")
    try:
        opened = []
        api = ApiClient(BASE, http_client=env.client)
        api.login("mgr.one", "Mgmt-Password-Correct-2")
        page = PurchaseDashboardPage(api, runner, opener=lambda u: opened.append(u) or True)
        qtbot.addWidget(page)
        load(qtbot, page)
        assert page.table.rowCount() == 9
        for r in range(page.table.rowCount()):
            number = cell(page, r, 0)
            rid = int(number[1:])
            link_button(page, r).click()
            assert opened[-1] == url(rid), number
        assert len(opened) == 9 and page.card_values["unassigned"].text() == "2"
        assert "1,000.10 EUR" in page.confirmed_value.text() and "550.30 USD" in page.confirmed_value.text()
        env.set_web_base(None)
        api2 = ApiClient(BASE, http_client=env.client)
        api2.login("mgr.one", "Mgmt-Password-Correct-2")
        page2 = PurchaseDashboardPage(api2, runner, opener=lambda u: opened.append(u) or True)
        qtbot.addWidget(page2)
        load(qtbot, page2)
        assert all(not link_button(page2, r).isEnabled() for r in range(9)) and page2.status.text() == NO_LINK_BASE_TEXT
        assert len(opened) == 9
    finally:
        env.engine.dispose()


# ---- Stage 2: truncation indicator ------------------------------------------------------------------------------------------
WARNING = "Showing the first 50,000 orders only. Totals are incomplete."


def test_older_responses_without_the_new_fields_still_parse_as_not_truncated():
    assert "truncated" not in SUMMARY and "truncated" not in listing(ITEMS)
    s, p = parse_summary(SUMMARY), parse_listing(listing(ITEMS))
    assert (s.truncated, s.record_limit, p.truncated, p.record_limit) == (False, 0, False, 0)


def test_new_fields_are_parsed():
    s = parse_summary({**SUMMARY, "truncated": True, "record_limit": 50000})
    p = parse_listing({**listing(ITEMS), "truncated": True, "record_limit": 50000})
    assert (s.truncated, s.record_limit, p.truncated, p.record_limit) == (True, 50000, True, 50000)
    assert parse_summary({**SUMMARY, "truncated": False, "record_limit": 50000}).truncated is False


@pytest.mark.parametrize("extra", [{"truncated": "yes"}, {"truncated": 1}, {"truncated": []}, {"record_limit": "50000"}, {"record_limit": True},
                                   {"record_limit": -1}, {"record_limit": 1.5}])
def test_wrongly_typed_new_fields_are_an_unexpected_response(extra):
    with pytest.raises(errors.UnexpectedResponse):
        parse_summary({**SUMMARY, **extra})
    with pytest.raises(errors.UnexpectedResponse):
        parse_listing({**listing(ITEMS), **extra})


def test_no_warning_when_the_result_is_not_truncated(qtbot, make_page):
    page = load(qtbot, make_page())
    assert page.truncation_warning.isHidden() and page.truncation_warning.text() == ""


def test_no_warning_for_an_explicit_false(qtbot, make_page):
    fake = Fake(**{"/purchases/summary": {**SUMMARY, "truncated": False, "record_limit": 50000},
                   "/purchases": {**listing(ITEMS), "truncated": False, "record_limit": 50000}})
    assert load(qtbot, make_page(fake)).truncation_warning.isHidden()


def test_the_warning_shows_the_exact_text_when_truncated(qtbot, make_page):
    fake = Fake(**{"/purchases/summary": {**SUMMARY, "truncated": True, "record_limit": 50000},
                   "/purchases": {**listing(ITEMS), "truncated": True, "record_limit": 50000}})
    page = load(qtbot, make_page(fake))
    assert not page.truncation_warning.isHidden() and page.truncation_warning.text() == WARNING
    assert page.truncation_warning.text() in all_text(page)


def test_the_warning_uses_the_limit_the_backend_reports(qtbot, make_page):
    fake = Fake(**{"/purchases/summary": {**SUMMARY, "truncated": True, "record_limit": 1234}})
    assert load(qtbot, make_page(fake)).truncation_warning.text() == "Showing the first 1,234 orders only. Totals are incomplete."


def test_a_truncated_flag_without_a_limit_still_warns_without_a_number(qtbot, make_page):
    page = load(qtbot, make_page(Fake(**{"/purchases/summary": {**SUMMARY, "truncated": True}})))
    assert not page.truncation_warning.isHidden() and "Totals are incomplete" in page.truncation_warning.text()


def test_the_warning_disappears_when_a_refresh_is_no_longer_truncated(qtbot, make_page):
    fake = Fake(**{"/purchases/summary": {**SUMMARY, "truncated": True, "record_limit": 50000}})
    page = load(qtbot, make_page(fake))
    assert not page.truncation_warning.isHidden()
    fake.responses["/purchases/summary"] = SUMMARY
    fake.responses["/purchases"] = listing(ITEMS)
    page.reload_all()
    qtbot.waitUntil(lambda: page.truncation_warning.isHidden() and page.progress.isHidden(), timeout=8000)


def test_existing_cards_and_table_are_unaffected_by_truncation(qtbot, make_page):
    fake = Fake(**{"/purchases/summary": {**SUMMARY, "truncated": True, "record_limit": 50000}})
    page = load(qtbot, make_page(fake))
    assert page.card_values["total"].text() == "9" and page.table.rowCount() == 3 and page.freshness.text().startswith("Data synchronised")


# ---- Stage 3: last synchronisation status ------------------------------------------------------------------------------------
def test_parse_sync_status_accepts_every_state():
    for state in ("success", "partial", "failed", "running", "interrupted", "never_synced"):
        parsed = parse_sync_status(sync_status(state))
        assert parsed.state == state and parsed.stale_after_seconds == 3600
    ok = parse_sync_status(SYNC_OK)
    assert ok.latest_attempt.records_seen == 20308 and ok.last_success.finished_at == "2026-12-14T10:15:00Z"
    assert parse_sync_status(sync_status("never_synced", success=False)).latest_attempt is None
    assert parse_sync_status(sync_status("failed", success=False)).last_success is None


@pytest.mark.parametrize("bad", [
    None, [], "success", {}, {**SYNC_OK, "state": "exploded"}, {**SYNC_OK, "state": None}, {**SYNC_OK, "state": 1},
    {**SYNC_OK, "stale_after_seconds": "3600"}, {**SYNC_OK, "stale_after_seconds": True}, {**SYNC_OK, "stale_after_seconds": -1},
    {k: v for k, v in SYNC_OK.items() if k != "stale_after_seconds"}, {**SYNC_OK, "latest_attempt": "x"},
    {**SYNC_OK, "latest_attempt": {**SYNC_OK["latest_attempt"], "records_seen": -1}},
    {**SYNC_OK, "latest_attempt": {**SYNC_OK["latest_attempt"], "records_seen": True}},
    {**SYNC_OK, "latest_attempt": {**SYNC_OK["latest_attempt"], "error_code": 5}},
    {**SYNC_OK, "latest_attempt": {k: v for k, v in SYNC_OK["latest_attempt"].items() if k != "status"}},
    {**SYNC_OK, "last_success": {**SYNC_OK["last_success"], "started_at": 7}},
    {**SYNC_OK, "last_success": {**SYNC_OK["last_success"], "mode": "x" * 65}},
    {**SYNC_OK, "state": "never_synced"},                       # never_synced cannot come with an attempt
    {**SYNC_OK, "latest_attempt": None},                         # any other state needs an attempt
])
def test_parse_sync_status_rejects_malformed_payloads(bad):
    with pytest.raises(errors.UnexpectedResponse):
        parse_sync_status(bad)


def test_a_successful_sync_shows_the_last_success_time_and_no_warning(qtbot, make_page):
    page = load(qtbot, make_page())
    assert page.sync_warning.isHidden() and page.sync_warning.text() == ""
    assert page.last_sync.text().startswith("Last successful synchronisation: 2026-12-14 ")
    assert page.last_sync.text() in all_text(page)


@pytest.mark.parametrize("state,code,fragment", [
    ("failed", "database_error", "last synchronisation failed"),
    ("partial", None, "incomplete"),
    ("interrupted", None, "did not finish"),
    ("running", None, "in progress"),
])
def test_a_problem_state_shows_the_warning_and_keeps_the_last_success(qtbot, make_page, state, code, fragment):
    page = load(qtbot, make_page(Fake(**{"/purchases/sync-status": sync_status(state, code=code)})))
    assert not page.sync_warning.isHidden() and fragment in page.sync_warning.text()
    assert page.sync_warning.text() in all_text(page)
    assert page.last_sync.text().startswith("Last successful synchronisation: ")
    assert page.table.rowCount() == 3 and page.card_values["total"].text() == "9"       # the rest of the page is unaffected
    if code:
        assert code not in page.sync_warning.text()                                      # the raw code is never shown


def test_never_synced_shows_a_warning_and_no_success_time(qtbot, make_page):
    page = load(qtbot, make_page(Fake(**{"/purchases/sync-status": sync_status("never_synced", success=False)})))
    assert "No synchronisation has been recorded" in page.sync_warning.text() and not page.sync_warning.isHidden()
    assert page.last_sync.text() == "No successful synchronisation recorded."


@pytest.mark.parametrize("state", ["failed", "interrupted"])
def test_failed_and_interrupted_say_the_data_is_from_the_last_success_when_there_is_one(qtbot, make_page, state):
    page = load(qtbot, make_page(Fake(**{"/purchases/sync-status": sync_status(state, success=True, code="timeout" if state == "failed" else None)})))
    text = page.sync_warning.text()
    assert not page.sync_warning.isHidden() and "from the last successful synchronisation" in text
    assert "no successful synchronisation is available" not in text
    assert page.last_sync.text().startswith("Last successful synchronisation: ")


@pytest.mark.parametrize("state", ["failed", "interrupted"])
def test_failed_and_interrupted_say_plainly_when_no_success_exists(qtbot, make_page, state):
    page = load(qtbot, make_page(Fake(**{"/purchases/sync-status": sync_status(state, success=False, code="timeout" if state == "failed" else None)})))
    text = page.sync_warning.text()
    assert not page.sync_warning.isHidden() and "no successful synchronisation is available" in text
    assert "from the last successful synchronisation" not in text
    assert page.last_sync.text() == "No successful synchronisation recorded."
    assert page.table.rowCount() == 3                                                    # the rest of the page still loads


def test_the_warning_text_is_chosen_by_the_pure_helper():
    from desktop.ui.purchase_page import sync_warning_text
    assert sync_warning_text("failed", True) != sync_warning_text("failed", False)
    assert sync_warning_text("interrupted", True) != sync_warning_text("interrupted", False)
    assert sync_warning_text("success", True) is None and sync_warning_text("success", False) is None
    assert sync_warning_text("exploded", True) is None
    assert sync_warning_text("partial", True) == sync_warning_text("partial", False)


def test_the_warning_updates_when_the_last_success_appears_between_refreshes(qtbot, make_page):
    fake = Fake(**{"/purchases/sync-status": sync_status("failed", success=False, code="timeout")})
    page = load(qtbot, make_page(fake))
    assert "no successful synchronisation is available" in page.sync_warning.text()
    fake.responses["/purchases/sync-status"] = sync_status("failed", success=True, code="timeout")
    page.reload_all()
    qtbot.waitUntil(lambda: "from the last successful synchronisation" in page.sync_warning.text() and page.progress.isHidden(), timeout=8000)


@pytest.mark.parametrize("broken", [500, 503, 403, 404, {"state": "exploded"}, {"nope": 1}, "text"])
def test_a_failing_status_endpoint_does_not_break_the_page(qtbot, make_page, broken):
    page = load(qtbot, make_page(Fake(**{"/purchases/sync-status": broken})))
    assert page.table.rowCount() == 3 and page.card_values["total"].text() == "9"
    assert page.freshness.text().startswith("Data synchronised") and not page.status.text().startswith("Error")
    assert page.sync_warning.isHidden() and page.last_sync.text() == ""


def test_a_missing_status_route_on_an_older_server_does_not_break_the_page(qtbot, make_page):
    fake = Fake()
    del fake.responses["/purchases/sync-status"]                                          # the fake raises for an unknown path
    page = load(qtbot, make_page(fake))
    assert page.table.rowCount() == 3 and page.sync_warning.isHidden() and page.last_sync.text() == ""


def test_an_expired_session_on_the_status_call_still_signals_expiry(qtbot, make_page):
    page = make_page(Fake(**{"/purchases/sync-status": 401}))
    with qtbot.waitSignal(page.session_expired, timeout=8000):
        page.ensure_loaded()


def test_the_warning_clears_when_a_refresh_succeeds(qtbot, make_page):
    fake = Fake(**{"/purchases/sync-status": sync_status("failed", code="timeout")})
    page = load(qtbot, make_page(fake))
    assert not page.sync_warning.isHidden()
    fake.responses["/purchases/sync-status"] = SYNC_OK
    page.reload_all()
    qtbot.waitUntil(lambda: page.sync_warning.isHidden() and page.progress.isHidden(), timeout=8000)
    assert page.last_sync.text().startswith("Last successful synchronisation:")


def test_a_failing_status_refresh_clears_a_stale_warning_without_breaking_the_page(qtbot, make_page):
    fake = Fake(**{"/purchases/sync-status": sync_status("failed")})
    page = load(qtbot, make_page(fake))
    fake.responses["/purchases/sync-status"] = 500
    page.reload_all()
    qtbot.waitUntil(lambda: page.sync_warning.isHidden() and page.progress.isHidden(), timeout=8000)
    assert page.table.rowCount() == 3 and page.last_sync.text() == ""


def test_the_status_labels_render_plain_text_only(qtbot, make_page):
    page = load(qtbot, make_page())
    assert page.sync_warning.textFormat() == Qt.PlainText and page.last_sync.textFormat() == Qt.PlainText


def test_a_list_only_page_change_does_not_refetch_the_status(qtbot, make_page):
    page = load(qtbot, make_page())
    before = [p for p, _ in page.fake.requests].count("/purchases/sync-status")
    page.search_edit.setText("P")
    page.apply_button.click()
    qtbot.waitUntil(lambda: page.progress.isHidden() and len(page.fake.list_params()) == 2, timeout=8000)
    assert [p for p, _ in page.fake.requests].count("/purchases/sync-status") == before == 1
