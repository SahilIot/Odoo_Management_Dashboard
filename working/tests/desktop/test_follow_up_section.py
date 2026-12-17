"""Stage 7B.3 desktop tests: the Follow-up section. Offscreen Qt. The backend is the REAL FastAPI app on in-memory SQLite with synthetic
orders, reached through an in-process proxy (no Odoo, no network, no PostgreSQL).

Synthetic data (tests/test_purchase_intelligence.py), business "today" 2026-12-14. Orders needing follow-up: Buyer Anna (id 5) P008 RFQ
about 15 days, P001 expected date passed 1 day, P005 no expected date; Buyer Ben (id 6) P003 expected date passed 30 days, P010 approval about
8 days; no buyer: P004 (104 days), P013 (4 days), P014 (no buyer only)."""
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
from desktop.ui import follow_up_section as fs, theme
from desktop.ui.follow_up_section import FollowUpSection
from desktop.ui.purchase_analytics_page import PurchaseAnalyticsPage
from desktop.ui.widgets import apply_theme_tree
from desktop.workers import TaskRunner
from tests.auth_support import fast_hasher  # noqa: F401
from tests.desktop.conftest import BASE
from tests.desktop.intelligence_support import INTEL, Proxy, meta_patch
from tests.purchase_support import PurchaseEnv
from tests.test_purchase_intelligence import ROWS

ROOT = Path(__file__).resolve().parents[2]
PEOPLE, FOLLOW_UP = INTEL + "/follow-up/people", INTEL + "/follow-up"
THEMES = pytest.mark.parametrize("name", theme.THEME_NAMES)
PEOPLE_ORDER = ["Buyer Anna", "Buyer Ben", "No responsible buyer"]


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
        s = FollowUpSection(theme.get_tokens(name), api, runner)
        qtbot.addWidget(s)
        s.resize(width, 1200)
        s.show()
        s.proxy = proxy
        return s
    return factory


def load(qtbot, s):
    s.ensure_loaded()
    qtbot.waitUntil(lambda: s.loaded and not s.loading, timeout=8000)
    return s


def column(table, c):
    return [table.item(r, c).text() for r in range(table.rowCount())]


def banner_kinds(s):
    return [s.banners.itemAt(i).widget().kind for i in range(s.banners.count())]


def choose(qtbot, s, row, count):
    s.select_person(row)
    qtbot.waitUntil(lambda: s.orders_table.rowCount() == count and s.orders_table.isVisible(), timeout=8000)


# ======================================================================== loading and the people table
def test_nothing_is_requested_until_the_section_is_loaded_and_loading_happens_once(qtbot, env, make):
    s = make(env)
    assert s.proxy.requests == [] and not s.loaded and s.people_table.rowCount() == 0
    load(qtbot, s)
    s.ensure_loaded()
    qtbot.wait(100)
    assert s.proxy.requests == [(PEOPLE, {"page": "1", "page_size": "25"})] and set(s.proxy.methods) == {"GET"}


def test_one_row_per_buyer_with_the_counts_and_the_cards(qtbot, env, make):
    s = load(qtbot, make(env))
    assert column(s.people_table, 0) == PEOPLE_ORDER
    assert column(s.people_table, 1) == ["3", "2", "3"]
    assert column(s.people_table, 2) == ["1", "1", "2"]                               # expected date passed
    assert column(s.people_table, 3) == ["0", "1", "0"] and column(s.people_table, 4) == ["1", "0", "0"]
    assert column(s.people_table, 5) == ["1", "0", "0"] and column(s.people_table, 6) == ["0", "0", "3"]
    assert column(s.people_table, 7) == ["15", "30", "104"]
    assert s.cards["people"].value_label.text() == "3" and s.cards["orders"].value_label.text() == "8"
    assert s.cards["no_buyer"].value_label.text() == "3"
    assert s.page_label.text() == "Page 1 of 1  |  3 people" and not s.prev_button.isEnabled() and not s.next_button.isEnabled()
    assert s.status_label.text().startswith("Cached data as of")
    assert s.people_table.item(2, 0).toolTip() == "No responsible buyer assigned in Odoo." and s.people_table.item(0, 0).toolTip() == ""


def test_the_notes_say_what_is_not_known(qtbot, env, make):
    s = load(qtbot, make(env))
    assert "Receipt status is unknown" in fs.RECEIPT_NOTE
    assert "phone numbers and email addresses are not part of the approved data" in fs.CONTACT_NOTE and "Supplier contacts" in fs.CONTACT_NOTE
    assert "not facts about the order" in fs.POINTS_NOTE and "do not say why" in fs.POINTS_NOTE
    texts = [n.text_label.text() for n in s.notes]
    assert fs.CONTACT_NOTE in texts and fs.POINTS_NOTE in texts and len(texts) == 3


def test_an_empty_cache_shows_an_honest_empty_state(qtbot, fast_hasher, make):
    e = PurchaseEnv(rows=[])
    try:
        s = load(qtbot, make(e))
        assert s.people_table.rowCount() == 0 and s.people_empty.isVisible() and not s.people_table.isVisible()
        assert s.cards["people"].value_label.text() == "0" and s.cards["orders"].value_label.text() == "0"
        assert s.cards["no_buyer"].value_label.text() == "0" and s.page_label.text() == "Page 1 of 1  |  0 people"
    finally:
        e.engine.dispose()


def test_people_paging_is_server_side_and_the_no_buyer_card_waits_for_its_page(qtbot, env, make, monkeypatch):
    monkeypatch.setattr(fs, "PEOPLE_PAGE_SIZE", 2)
    s = load(qtbot, make(env))
    assert column(s.people_table, 0) == PEOPLE_ORDER[:2] and s.pages == 2 and s.next_button.isEnabled() and not s.prev_button.isEnabled()
    assert s.cards["no_buyer"].value_label.text() == fs.DASH                           # not on this page: shown as unknown, not as zero
    s.next_button.click()
    qtbot.waitUntil(lambda: column(s.people_table, 0) == PEOPLE_ORDER[2:], timeout=8000)
    assert s.page == 2 and s.proxy.params(PEOPLE)[-1] == {"page": "2", "page_size": "2"}
    assert s.cards["no_buyer"].value_label.text() == "3" and not s.next_button.isEnabled() and s.prev_button.isEnabled()


# ======================================================================== the selected person's orders
def test_selecting_a_buyer_loads_their_orders_with_the_reasons_and_points_to_raise(qtbot, env, make):
    s = load(qtbot, make(env))
    choose(qtbot, s, 0, 3)
    assert s.proxy.params(FOLLOW_UP)[-1] == {"page": "1", "page_size": "25", "user_id": "5"}
    assert column(s.orders_table, 0) == ["P008", "P001", "P005"]
    assert column(s.orders_table, 1) == ["Alpha Ltd", "Alpha Ltd", "No supplier"]
    assert column(s.orders_table, 4) == ["2026-01-01", "2026-12-13", fs.DASH]
    what = column(s.orders_table, 5)
    assert "about 15 day(s)" in what[0] and "estimated" in what[0].lower()
    assert "1 day(s)" in what[1] and "receipt status unknown" in what[1].lower()
    assert "no expected delivery date" in what[2].lower()
    points = column(s.orders_table, 6)
    assert points[0] == fs.POINTS["rfq_over_14_days"] and points[1] == fs.POINTS["expected_date_passed"]
    assert points[2] == fs.POINTS["missing_expected_date"]
    assert s.orders_title.text() == "Orders to follow up with: Buyer Anna" and s.orders_page_label.text() == "Page 1 of 1  |  3 order(s)"


def test_the_row_for_orders_with_no_buyer_asks_for_unassigned_orders(qtbot, env, make):
    s = load(qtbot, make(env))
    choose(qtbot, s, 2, 3)
    assert s.proxy.params(FOLLOW_UP)[-1] == {"page": "1", "page_size": "25", "unassigned": "true"}
    assert column(s.orders_table, 0) == ["P004", "P013", "P014"] and set(column(s.orders_table, 3)) <= {"2026-08-01", "2026-12-01"}
    points = column(s.orders_table, 6)
    assert fs.POINTS["missing_buyer"] in points[0] and fs.POINTS["expected_date_passed"] in points[0]
    assert s.orders_title.text() == "Orders to follow up with: No responsible buyer"


def test_a_click_on_a_row_selects_that_person(qtbot, env, make):
    s = load(qtbot, make(env))
    s.people_table.selectRow(1)
    qtbot.waitUntil(lambda: column(s.orders_table, 0) == ["P003", "P010"], timeout=8000)
    assert s.selected.buyer == "Buyer Ben"


def test_orders_paging_is_server_side(qtbot, env, make, monkeypatch):
    monkeypatch.setattr(fs, "ORDERS_PAGE_SIZE", 2)
    s = load(qtbot, make(env))
    choose(qtbot, s, 0, 2)
    assert column(s.orders_table, 0) == ["P008", "P001"] and s.orders_pages == 2 and s.orders_next.isEnabled() and not s.orders_prev.isEnabled()
    s.orders_next.click()
    qtbot.waitUntil(lambda: column(s.orders_table, 0) == ["P005"], timeout=8000)
    assert s.proxy.params(FOLLOW_UP)[-1] == {"page": "2", "page_size": "2", "user_id": "5"} and s.orders_page == 2
    assert s.orders_page_label.text() == "Page 2 of 2  |  3 order(s)"
    assert s.proxy.count(PEOPLE) == 1                                               # paging the orders never reloads the people


def test_changing_the_person_returns_to_the_first_page(qtbot, env, make, monkeypatch):
    monkeypatch.setattr(fs, "ORDERS_PAGE_SIZE", 2)
    s = load(qtbot, make(env))
    choose(qtbot, s, 0, 2)
    s.orders_next.click()
    qtbot.waitUntil(lambda: column(s.orders_table, 0) == ["P005"], timeout=8000)
    s.select_person(1)
    qtbot.waitUntil(lambda: column(s.orders_table, 0) == ["P003", "P010"], timeout=8000)
    assert s.orders_page == 1 and s.proxy.params(FOLLOW_UP)[-1] == {"page": "1", "page_size": "2", "user_id": "6"}


def test_a_person_without_orders_in_the_answer_shows_an_empty_state(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[FOLLOW_UP] = lambda body: {**body, "items": [], "total": 0, "pages": 0}
    s = load(qtbot, make(env, proxy))
    s.select_person(0)
    qtbot.waitUntil(lambda: s.orders_empty.isVisible(), timeout=8000)
    assert not s.orders_table.isVisible() and "No order needing follow-up" in s.orders_empty.text_label.text()


def test_a_slow_answer_for_a_previous_person_cannot_overwrite_the_new_selection(qtbot, env, make, runner):
    proxy = Proxy(env)
    release = threading.Event()

    def hold_anna(body):
        if [i["buyer"]["name"] for i in body["items"] if i["buyer"]][:1] == ["Buyer Anna"]:
            release.wait(8)
        return body
    proxy.override[FOLLOW_UP] = hold_anna
    s = load(qtbot, make(env, proxy))
    try:
        s.select_person(0)
        qtbot.waitUntil(lambda: proxy.count(FOLLOW_UP) == 1, timeout=8000)
        s.select_person(1)
        qtbot.waitUntil(lambda: column(s.orders_table, 0) == ["P003", "P010"], timeout=8000)
        assert runner.pending == 1 and not release.is_set()
        release.set()
        qtbot.waitUntil(lambda: runner.pending == 0, timeout=8000)
        assert column(s.orders_table, 0) == ["P003", "P010"] and s.selected.buyer == "Buyer Ben"
        assert s.orders_title.text() == "Orders to follow up with: Buyer Ben"
    finally:
        release.set()


# ======================================================================== errors, session, stale, incomplete
def test_a_failed_people_request_shows_an_error_and_no_invented_rows(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[PEOPLE] = 500
    s = load(qtbot, make(env, proxy))
    assert s.people_message.isVisible() and "Error:" in s.people_message.text() and s.people_table.rowCount() == 0
    assert s.cards["people"].value_label.text() == fs.DASH and s.status_label.text().startswith("Error")
    assert s.refresh_button.isEnabled()
    proxy.override.pop(PEOPLE)
    s.refresh_button.click()
    qtbot.waitUntil(lambda: s.people_table.rowCount() == 3 and not s.people_message.isVisible(), timeout=8000)


def test_a_failed_orders_request_shows_an_error_for_the_orders_only(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[FOLLOW_UP] = 500
    s = load(qtbot, make(env, proxy))
    s.select_person(0)
    qtbot.waitUntil(lambda: s.orders_message.isVisible(), timeout=8000)
    assert "Error:" in s.orders_message.text() and not s.orders_table.isVisible() and s.people_table.rowCount() == 3


def test_an_unexpected_response_is_an_error_not_guessed_data(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[PEOPLE] = lambda body: {**body, "items": [{"orders": "many"}]}
    s = load(qtbot, make(env, proxy))
    assert s.people_message.isVisible() and s.people_table.rowCount() == 0


@pytest.mark.parametrize("path", [PEOPLE, FOLLOW_UP])
def test_an_ended_session_is_reported_to_the_window(qtbot, env, make, path):
    proxy = Proxy(env)
    s = make(env, proxy)
    if path == PEOPLE:
        proxy.override[path] = 401
        with qtbot.waitSignal(s.session_expired, timeout=8000):
            s.ensure_loaded()
        qtbot.waitUntil(lambda: not s.loading, timeout=8000)
        assert not s.people_message.isVisible()
    else:
        load(qtbot, s)
        proxy.override[path] = 401
        with qtbot.waitSignal(s.session_expired, timeout=8000):
            s.select_person(0)
        assert not s.orders_message.isVisible()


def test_stale_and_incomplete_data_are_flagged(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[PEOPLE] = meta_patch(cache={"stale": True, "state": "stale", "stale_reason": "database unavailable"}, complete=False,
                                        incomplete_reasons=["stale_cache_database_unavailable"])
    s = load(qtbot, make(env, proxy))
    assert banner_kinds(s) == ["stale"] and "older cached copy" in s.banners.itemAt(0).widget().text_label.text()
    proxy2 = Proxy(env)
    proxy2.override[PEOPLE] = meta_patch(complete=False, incomplete_reasons=["record_limit_reached"], truncated=True, record_limit=10)
    s2 = load(qtbot, make(env, proxy2))
    assert banner_kinds(s2) == ["partial"] and "(10)" in s2.banners.itemAt(0).widget().text_label.text()


def test_without_a_service_the_section_is_empty_and_says_so(qtbot):
    s = FollowUpSection(theme.LIGHT)
    qtbot.addWidget(s)
    assert not s.connected and s.status_label.text() == fs.NOT_CONNECTED_TEXT and not s.refresh_button.isEnabled()
    s.ensure_loaded()
    s.reload()
    s.select_person(0)
    assert s.requests_started == 0 and s.people_table.rowCount() == 0


# ======================================================================== read-only and source rules
def test_only_get_requests_are_made(qtbot, env, make):
    s = load(qtbot, make(env))
    choose(qtbot, s, 1, 2)
    s.refresh_button.click()
    qtbot.waitUntil(lambda: not s.loading, timeout=8000)
    assert set(s.proxy.methods) == {"GET"} and {p for p, _ in s.proxy.requests} == {PEOPLE, FOLLOW_UP}


def test_points_are_fixed_generic_questions_and_never_state_a_cause():
    assert set(fs.POINTS) == set(im.RULES)
    for text in fs.POINTS.values():
        assert text.startswith(("Ask", "Decide")) and "because" not in text.lower()
    banned = ("late", "unreceived", "undelivered", "failed", "negligen", "blame", "risk score")
    for text in (*fs.POINTS.values(), fs.CONTACT_NOTE, fs.POINTS_NOTE, fs.PEOPLE_NOTE):
        assert not any(w in text.lower() for w in banned), text


def test_the_module_has_no_forbidden_constructs_and_no_hardcoded_colours():
    src = (ROOT / "desktop/ui/follow_up_section.py").read_text()
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b", src)
    for banned in ("httpx", "sqlite", "psycopg", "os.environ", "subprocess", "QSettings", "logging", "xmlrpc", "from app"):
        assert banned not in src, banned
    assert set(re.findall(r"self\._api\.(\w+)", src)) == {"list_intelligence_follow_up_people", "list_intelligence_follow_up"}


def test_plain_text_labels_only(qtbot, env, make):
    s = load(qtbot, make(env))
    choose(qtbot, s, 0, 3)
    assert all(l.textFormat() == Qt.PlainText for l in s.findChildren(QLabel) if l.objectName() in
               {"follow_up_status", "people_message", "follow_up_orders_title", "follow_up_orders_message"})


# ======================================================================== themes, layout, page
@THEMES
def test_both_themes_render_with_tokens_only(qtbot, env, make, name):
    s = load(qtbot, make(env, name=name))
    t = theme.get_tokens(name)
    assert t["text_secondary"] in s.status_label.styleSheet() and t["overdue"] in s.people_message.styleSheet()
    choose(qtbot, s, 0, 3)
    assert s.grab().toImage().width() > 0


def test_switching_theme_restyles_in_place_without_a_request(qtbot, env, make):
    s = load(qtbot, make(env, name="light"))
    choose(qtbot, s, 0, 3)
    before, rows = len(s.proxy.requests), (column(s.people_table, 0), column(s.orders_table, 0))
    apply_theme_tree(s, theme.DARK)
    assert theme.DARK["text_secondary"] in s.status_label.styleSheet() and len(s.proxy.requests) == before
    assert (column(s.people_table, 0), column(s.orders_table, 0)) == rows


def test_the_page_loads_the_follow_up_section_lazily_once(qtbot, runner, env):
    proxy = Proxy(env)
    api = ApiClient(BASE, http_client=proxy.http())
    api._set_token("synthetic-test-token")
    page = PurchaseAnalyticsPage(theme.get_tokens("light"), api, runner)
    qtbot.addWidget(page)
    page.show()
    assert proxy.requests == [] and page.follow_up.requests_started == 0
    page.show_section("follow_up")
    qtbot.waitUntil(lambda: page.follow_up.loaded and not page.follow_up.loading, timeout=8000)
    assert proxy.count(PEOPLE) == 1 and page.follow_up.people_table.rowCount() == 3 and page.attention.requests_started == 0
    page.show_section("attention")
    page.show_section("follow_up")
    page.ensure_loaded()
    qtbot.wait(100)
    assert proxy.count(PEOPLE) == 1
    with qtbot.waitSignal(page.session_expired, timeout=8000):
        proxy.override[PEOPLE] = 401
        page.follow_up.refresh_button.click()
    page.invalidate()
    assert not page.follow_up.loading
