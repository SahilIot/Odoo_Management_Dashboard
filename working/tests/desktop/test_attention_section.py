"""Stage 7B.1c desktop tests: the Purchase attention section and its response parser. Offscreen Qt. The backend is the REAL FastAPI app on
in-memory SQLite with synthetic orders, reached through an in-process proxy (no Odoo, no network, no PostgreSQL).

Business "today" in the test clock is 2026-12-14 (see tests/test_purchase_intelligence.py)."""
import copy
import re
from datetime import timedelta
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtWidgets import QLabel
from sqlalchemy.orm import Session

from app.models.sync import SyncRun
from desktop.api import attention_models as am
from desktop.api.client import ApiClient
from desktop.api.errors import UnexpectedResponse
from desktop.ui import attention_section as at, theme
from desktop.ui.attention_section import AttentionSection
from desktop.ui.widgets import StateBanner, apply_theme_tree
from desktop.workers import TaskRunner
from tests.auth_support import T0, fast_hasher  # noqa: F401
from tests.desktop.conftest import BASE
from tests.desktop.intelligence_support import INTEL, Proxy, meta_patch
from tests.purchase_support import PurchaseEnv
from tests.test_purchase_intelligence import ROWS

ROOT = Path(__file__).resolve().parents[2]
THEMES = pytest.mark.parametrize("name", theme.THEME_NAMES)
ATTENTION, FOLLOW_UP = INTEL + "/attention", INTEL + "/follow-up"
ORDER_OF_NUMBERS = ["P004", "P013", "P003", "P008", "P010", "P001", "P005", "P014"]       # the service's order for the synthetic data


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
        s = AttentionSection(theme.get_tokens(name), api, runner)
        qtbot.addWidget(s)
        s.resize(width, 900)
        s.show()
        s.proxy = proxy
        return s
    return factory


def add_run(env, status="success"):
    with Session(env.engine) as s:
        s.add(SyncRun(source_environment="TEST", model="purchase.order", mode="full", status=status, started_at=T0 - timedelta(minutes=10),
                      finished_at=T0 - timedelta(minutes=5), records_seen=14))
        s.commit()


def settled(qtbot, s):
    qtbot.waitUntil(lambda: s.loaded and not s.loading, timeout=8000)
    return s


def load(qtbot, s):
    s.ensure_loaded()
    return settled(qtbot, s)


def column(s, c):
    return [s.table.item(r, c).text() for r in range(s.table.rowCount())]


def banner_kinds(s):
    return [s.banners.itemAt(i).widget().kind for i in range(s.banners.count())]


def raw(env, path, **params):
    return env.get(path, "mgr.one", **params).json()


# ======================================================================== parser
def test_the_parser_accepts_the_real_response_and_keeps_every_figure(env):
    a = am.parse_attention(raw(env, ATTENTION))
    assert (a.approval.total, a.approval.over_threshold, a.approval.not_assessable, a.approval.oldest_days) == (3, 1, 1, 8)
    assert (a.rfq.total, a.rfq.over_threshold, a.rfq.not_assessable, a.rfq.oldest_days) == (2, 1, 0, 15)
    assert a.basis == "Estimated" and "date_order" in a.age_note
    assert [(b.bucket, b.count, b.over_threshold) for b in a.approval.ageing][:3] == [("0-7 days", 1, False), ("8-14 days", 1, True), ("15-30 days", 0, True)]


@pytest.mark.parametrize("edit", [
    lambda d: d.pop("approval"), lambda d: d.update(approval=[]), lambda d: d["approval"].update(total=-1),
    lambda d: d["approval"].update(total="3"), lambda d: d["approval"].update(total=True), lambda d: d["approval"].update(over_threshold=99),
    lambda d: d["approval"].update(not_assessable=7), lambda d: d["rfq"]["ageing"][0].update(count=-1),
    lambda d: d["rfq"]["ageing"][0].update(over_threshold="yes"), lambda d: d["rfq"].update(ageing=d["rfq"]["ageing"] * 3),
    lambda d: d["rfq"].update(oldest_days=-4), lambda d: d.update(basis="Guessed"), lambda d: d.pop("age_note"),
    lambda d: d.update(meta=None), lambda d: d["rfq"]["ageing"][0].pop("bucket")])
def test_the_parser_rejects_anything_unexpected_instead_of_guessing(env, edit):
    data = copy.deepcopy(raw(env, ATTENTION))
    edit(data)
    with pytest.raises(UnexpectedResponse):
        am.parse_attention(data)


def test_the_parser_rejects_a_non_object():
    for bad in (None, [], "x", 5):
        with pytest.raises(UnexpectedResponse):
            am.parse_attention(bad)


# ======================================================================== helpers
def test_text_helpers():
    assert at.ist_date("2026-12-06T08:00:00Z") == "2026-12-06" and at.ist_date("2026-12-06T18:30:00Z") == "2026-12-07"
    assert at.ist_date("2026-12-06T18:29:59Z") == "2026-12-06"
    assert [at.ist_date(v) for v in (None, "", "garbage", 5)] == [at.DASH] * 4
    assert at.as_of_text(None) == "Never synchronised" and at.as_of_text("2026-12-14T09:55:00Z") == "Cached data as of 2026-12-14 09:55 UTC"
    assert "10" in at.incomplete_text("record_limit_reached", 10) and "older cached copy" in at.incomplete_text("stale_cache_database_unavailable", 1)
    assert "never synced" in at.incomplete_text("sync_never_synced", 1) and "incomplete" in at.incomplete_text("something_new", 1)


def test_exact_labels():
    assert at.RULE_LABELS["expected_date_passed"] == "Expected date passed — receipt status unknown"
    assert at.KPI_SUPPORT["expected_date_passed"] == "Receipt status unknown"
    assert "date_order" in at.ESTIMATE_NOTE and "not available" in at.ESTIMATE_NOTE and "not assessable" in at.ESTIMATE_NOTE
    assert "Receipt status is unknown" in at.RECEIPT_NOTE and "not labelled late or unreceived" in at.RECEIPT_NOTE


# ======================================================================== loading and content
def test_nothing_is_requested_until_the_section_is_shown_and_cards_start_as_dashes(qtbot, env, make):
    s = make(env)
    assert s.proxy.requests == [] and not s.loaded
    assert all(c.value_label.text() == "—" for c in s.cards.values())
    assert s.table.rowCount() == 0 and s.summaries["approval"].text() == "—"


def test_the_first_load_makes_exactly_two_read_only_requests(qtbot, env, make):
    s = load(qtbot, make(env))
    assert sorted(p for p, _ in s.proxy.requests) == [ATTENTION, FOLLOW_UP] and set(s.proxy.methods) == {"GET"}
    assert s.proxy.params(FOLLOW_UP) == [{"page": "1", "page_size": "25"}]
    s.ensure_loaded()
    assert len(s.proxy.requests) == 2                                      # only the first call loads


def test_kpi_cards_show_the_counts_with_their_basis(qtbot, env, make):
    s = load(qtbot, make(env))
    values = {k: c.value_label.text() for k, c in s.cards.items()}
    assert values == {"expected_date_passed": "4", "approval_over_7_days": "1", "rfq_over_14_days": "1", "missing_expected_date": "1",
                      "missing_buyer": "3"}
    assert s.cards["expected_date_passed"].supporting_label.text() == "Receipt status unknown"
    assert s.cards["approval_over_7_days"].supporting_label.text() == "Estimated from the order date; 1 not assessable (no order date)"
    assert s.cards["rfq_over_14_days"].supporting_label.text() == "Estimated from the order date; 0 not assessable (no order date)"
    assert s.cards["missing_expected_date"].supporting_label.text() == "Confirmed orders only"
    assert s.cards["missing_buyer"].supporting_label.text() == "Open orders only"
    assert s.cards["expected_date_passed"].state == "warning" and s.cards["missing_buyer"].state == "info"


def test_ageing_charts_and_summaries_are_estimates_and_count_missing_dates_separately(qtbot, env, make):
    s = load(qtbot, make(env))
    approval = dict((l, (v, r)) for l, v, r in s.charts["approval"].data())
    assert approval["0-7 days"] == (1, "accent") and approval["8-14 days"] == (1, "warning") and approval["15-30 days"] == (0, "warning")
    assert sum(v for v, _ in approval.values()) == 2                         # the order without a date is NOT in any bucket
    rfq = dict((l, (v, r)) for l, v, r in s.charts["rfq"].data())
    assert rfq["8-14 days"] == (1, "accent") and rfq["15-30 days"] == (1, "warning")
    assert s.summaries["approval"].text() == ("3 order(s) awaiting approval  |  over 7 days (estimated): 1  |  "
                                              "not assessable, no order date: 1  |  oldest: about 8 day(s)")
    assert s.summaries["rfq"].text().startswith("2 order(s) RFQ / RFQ Sent  |  over 14 days (estimated): 1  |  not assessable, no order date: 0")
    assert "(estimate)" in s.panels["approval"].heading.subtitle_label.text() and "approval date is not available" in s.panels["approval"].heading.subtitle_label.text()
    assert "RFQ ageing (estimated)" == s.panels["rfq"].heading.title_label.text()
    assert "date the RFQ was sent is not available" in s.panels["rfq"].heading.subtitle_label.text()


def test_the_table_lists_the_orders_with_supplier_buyer_dates_and_reasons(qtbot, env, make):
    s = load(qtbot, make(env))
    assert column(s, 0) == ORDER_OF_NUMBERS and s.total == 8 and s.page_label.text() == "Page 1 of 1  |  8 order(s)"
    assert [s.table.horizontalHeaderItem(i).text() for i in range(7)] == list(at.TABLE_HEADERS)
    assert not s.empty_state.isVisible() and s.table.isVisible() and not s.table_message.isVisible()
    first = [s.table.item(0, c).text() for c in range(7)]
    assert first == ["P004", "Alpha Ltd", "Not assigned", "Purchase Order", "2026-08-01", "2026-09-01",
                     "Expected date passed — receipt status unknown: 104 day(s)\nOpen order with no assigned buyer"]
    by_number = {s.table.item(r, 0).text(): r for r in range(s.table.rowCount())}
    assert s.table.item(by_number["P013"], 1).text() == "No supplier"
    p010 = by_number["P010"]
    assert s.table.item(p010, 6).text() == "Awaiting approval for more than 7 days (estimated from order date): about 8 day(s)"
    assert "Estimated from the order date" in s.table.item(p010, 6).toolTip()
    p005 = by_number["P005"]
    assert s.table.item(p005, 5).text() == "—" and s.table.item(p005, 6).text() == "Confirmed order with no expected delivery date"


def test_the_table_shows_buyer_names_where_they_exist(qtbot, env, make):
    s = load(qtbot, make(env))
    by_number = {s.table.item(r, 0).text(): r for r in range(s.table.rowCount())}
    assert s.table.item(by_number["P003"], 2).text() == "Buyer Ben" and s.table.item(by_number["P003"], 1).text() == "Beta GmbH"
    assert at.ORDER_NOTE.endswith("This is not a risk score.") and s.panels["table"].heading.subtitle_label.text() == at.ORDER_NOTE


def test_the_two_notes_about_receipts_and_estimates_are_always_visible(qtbot, env, make):
    s = make(env)
    shown = [n.text_label.text() for n in s.notes]
    assert shown == [at.RECEIPT_NOTE, at.ESTIMATE_NOTE] and all(n.isVisible() for n in s.notes)


# ======================================================================== status, banners
def test_status_text_and_banners_for_a_synchronised_cache(qtbot, env, make):
    add_run(env)
    s = load(qtbot, make(env))
    assert s.status_label.text().startswith("Cached data as of ") and s.status_label.text().endswith(" UTC")
    assert banner_kinds(s) == [] and not s.loading_state.is_running and s.refresh_button.isEnabled()


def test_a_cache_that_was_never_synchronised_is_flagged_as_incomplete(qtbot, env, make):
    s = load(qtbot, make(env))                      # the fixture has no successful synchronisation
    assert banner_kinds(s) == ["partial"] and "never synced" in s.banners.itemAt(0).widget().text_label.text()


def test_stale_cache_banner(qtbot, env, make):
    add_run(env)
    proxy = Proxy(env)
    patch = meta_patch(cache={"stale": True, "state": "stale", "stale_reason": "database unavailable"}, complete=False,
                       incomplete_reasons=["stale_cache_database_unavailable"])
    proxy.override[ATTENTION] = patch
    proxy.override[FOLLOW_UP] = meta_patch(cache={"stale": True, "state": "stale", "stale_reason": "x"}, complete=False,
                                           incomplete_reasons=["stale_cache_database_unavailable"])
    s = load(qtbot, make(env, proxy))
    assert banner_kinds(s) == ["stale"] and "older cached copy" in s.banners.itemAt(0).widget().text_label.text()


def test_truncated_data_banner_names_the_record_limit(qtbot, env, make):
    add_run(env)
    proxy = Proxy(env)
    proxy.override[ATTENTION] = meta_patch(truncated=True, record_limit=10, complete=False, incomplete_reasons=["record_limit_reached"])
    proxy.override[FOLLOW_UP] = meta_patch(truncated=True, record_limit=10, complete=False, incomplete_reasons=["record_limit_reached"])
    s = load(qtbot, make(env, proxy))
    assert banner_kinds(s) == ["partial"] and "(10)" in s.banners.itemAt(0).widget().text_label.text()


# ======================================================================== filters and paging
def test_clicking_a_card_filters_the_table_but_not_the_counts(qtbot, env, make):
    s = load(qtbot, make(env))
    s.cards["missing_buyer"].clicked.emit()
    qtbot.waitUntil(lambda: column(s, 0) == ["P004", "P013", "P014"], timeout=8000)
    assert s.rule == "missing_buyer" and s.rule_combo.currentData() == "missing_buyer" and s.cards["missing_buyer"].selected
    assert s.proxy.params(FOLLOW_UP)[-1] == {"page": "1", "page_size": "25", "rule": "missing_buyer"}
    assert s.cards["expected_date_passed"].value_label.text() == "4" and s.total == 3
    s.rule_combo.setCurrentIndex(0)
    qtbot.waitUntil(lambda: s.total == 8, timeout=8000)
    assert s.rule is None and not any(c.selected for c in s.cards.values())


@pytest.mark.parametrize("rule,numbers", [("expected_date_passed", ["P004", "P013", "P003", "P001"]), ("approval_over_7_days", ["P010"]),
                                          ("rfq_over_14_days", ["P008"]), ("missing_expected_date", ["P005"])])
def test_every_reason_filter(qtbot, env, make, rule, numbers):
    s = load(qtbot, make(env))
    s.select_rule(rule)
    qtbot.waitUntil(lambda: column(s, 0) == numbers, timeout=8000)


def test_server_side_paging(qtbot, env, make, monkeypatch):
    monkeypatch.setattr(at, "PAGE_SIZE", 3)
    s = load(qtbot, make(env))
    assert column(s, 0) == ORDER_OF_NUMBERS[:3] and s.pages == 3 and s.page_label.text() == "Page 1 of 3  |  8 order(s)"
    assert not s.prev_button.isEnabled() and s.next_button.isEnabled()
    s.next_button.click()
    qtbot.waitUntil(lambda: column(s, 0) == ORDER_OF_NUMBERS[3:6], timeout=8000)
    assert s.page == 2 and s.prev_button.isEnabled() and s.next_button.isEnabled()
    assert s.proxy.params(FOLLOW_UP)[-1]["page"] == "2" and s.proxy.params(FOLLOW_UP)[-1]["page_size"] == "3"
    s.next_button.click()
    qtbot.waitUntil(lambda: column(s, 0) == ORDER_OF_NUMBERS[6:], timeout=8000)
    assert s.page == 3 and not s.next_button.isEnabled()
    s.prev_button.click()
    qtbot.waitUntil(lambda: s.page == 2 and column(s, 0) == ORDER_OF_NUMBERS[3:6], timeout=8000)
    assert s.proxy.count(ATTENTION) == 1                                       # paging never reloads the ageing


def test_changing_the_filter_returns_to_page_one(qtbot, env, make, monkeypatch):
    monkeypatch.setattr(at, "PAGE_SIZE", 2)
    s = load(qtbot, make(env))
    assert column(s, 0) == ORDER_OF_NUMBERS[:2] and s.proxy.count(FOLLOW_UP) == 1
    s.next_button.click()
    # wait for page 2's OWN records (not the page-1 rows still on screen) and for its request to be recorded
    qtbot.waitUntil(lambda: column(s, 0) == ORDER_OF_NUMBERS[2:4] and s.proxy.count(FOLLOW_UP) == 2, timeout=8000)
    assert s.page == 2 and s.proxy.params(FOLLOW_UP)[-1] == {"page": "2", "page_size": "2"}
    s.select_rule("expected_date_passed")
    # the filtered request is recorded AND its answer is on screen: the rows differ from the page-2 rows shown a moment ago
    qtbot.waitUntil(lambda: s.proxy.count(FOLLOW_UP) == 3 and column(s, 0) == ["P004", "P013"], timeout=8000)
    assert s.page == 1 and s.rule == "expected_date_passed" and s.total == 4
    assert s.page_label.text() == "Page 1 of 2  |  4 order(s)"
    assert s.proxy.params(FOLLOW_UP) == [{"page": "1", "page_size": "2"}, {"page": "2", "page_size": "2"},
                                         {"page": "1", "page_size": "2", "rule": "expected_date_passed"}]


def test_a_slow_old_page_answer_cannot_overwrite_the_newer_filtered_results(qtbot, env, make, runner, monkeypatch):
    """The page-2 answer is held back (inside the proxy's per-response ``override`` hook, because ``Proxy.gate`` holds every request on a
    path) until the filtered answer is already on screen; when it is finally delivered it must be ignored."""
    import threading
    monkeypatch.setattr(at, "PAGE_SIZE", 2)
    proxy = Proxy(env)
    release = threading.Event()

    def hold_page_two(body):                                       # runs in the worker thread, after the real answer was computed
        if body["page"] == 2:
            release.wait(8)
        return body
    proxy.override[FOLLOW_UP] = hold_page_two
    s = load(qtbot, make(env, proxy))
    try:
        s.next_button.click()
        qtbot.waitUntil(lambda: proxy.count(FOLLOW_UP) == 2, timeout=8000)             # page 2 was requested; its answer is held
        s.select_rule("approval_over_7_days")
        qtbot.waitUntil(lambda: column(s, 0) == ["P010"] and s.total == 1, timeout=8000)
        assert runner.pending == 1 and not release.is_set()                           # the old page-2 answer has not been delivered yet
        assert proxy.params(FOLLOW_UP)[1:] == [{"page": "2", "page_size": "2"},
                                               {"page": "1", "page_size": "2", "rule": "approval_over_7_days"}]
        release.set()
        qtbot.waitUntil(lambda: runner.pending == 0, timeout=8000)                    # the old answer has now been delivered
        assert column(s, 0) == ["P010"] and s.page == 1 and s.pages == 1 and s.total == 1 and s.rule == "approval_over_7_days"
        assert s.page_label.text() == "Page 1 of 1  |  1 order(s)" and not s.table_message.isVisible()
        assert not s.prev_button.isEnabled() and not s.next_button.isEnabled() and s.cards["approval_over_7_days"].selected
    finally:
        release.set()


def test_with_both_answers_held_the_filtered_results_win_whichever_answer_arrives_first(qtbot, env, make, runner, monkeypatch):
    """``Proxy.gate`` holds every request on a path, so both answers are released together and may arrive in either order."""
    import threading
    monkeypatch.setattr(at, "PAGE_SIZE", 2)
    proxy = Proxy(env)
    s = load(qtbot, make(env, proxy))
    gate = proxy.gate[FOLLOW_UP] = threading.Event()
    try:
        s.next_button.click()
        qtbot.waitUntil(lambda: proxy.count(FOLLOW_UP) == 2, timeout=8000)
        s.select_rule("approval_over_7_days")
        qtbot.waitUntil(lambda: proxy.count(FOLLOW_UP) == 3, timeout=8000)
        assert runner.pending == 2 and column(s, 0) == ORDER_OF_NUMBERS[:2]               # nothing has been answered yet
        gate.set()
        qtbot.waitUntil(lambda: runner.pending == 0, timeout=8000)
        assert column(s, 0) == ["P010"] and s.page == 1 and s.total == 1 and s.rule == "approval_over_7_days"
        assert not s.table_message.isVisible() and s.page_label.text() == "Page 1 of 1  |  1 order(s)"
    finally:
        gate.set()


# ======================================================================== empty, error, expired, stale answers
def test_empty_state(qtbot, env, make):
    proxy = Proxy(env)
    s = make(env, proxy)
    proxy.override[FOLLOW_UP] = lambda body: {**body, "items": [], "total": 0, "pages": 0, "rule_counts": {k: 0 for k in body["rule_counts"]}}
    load(qtbot, s)
    assert s.table.rowCount() == 0 and not s.table.isVisible() and s.empty_state.isVisible()
    assert s.empty_state.title_label.text() == "No orders to show" and "cached data" in s.empty_state.text_label.text()
    assert all(c.value_label.text() == "0" and c.state == "normal" for c in s.cards.values())      # a true zero is shown as zero
    assert s.page_label.text() == "Page 1 of 1  |  0 order(s)"


def test_table_error_shows_a_message_and_no_old_figures_and_refresh_recovers(qtbot, env, make):
    proxy = Proxy(env)
    s = make(env, proxy)
    proxy.override[FOLLOW_UP] = 500
    load(qtbot, s)
    assert s.table_message.isVisible() and s.table_message.text().startswith("Error: ") and "Refresh" in s.table_message.text()
    assert s.table.rowCount() == 0 and not s.table.isVisible() and s.status_label.text().startswith("Error: ")
    assert all(c.value_label.text() == "—" and c.supporting_label.text() == "Could not be loaded" for c in s.cards.values())
    assert s.charts["approval"].data() != []                                   # the other part still loaded independently
    del proxy.override[FOLLOW_UP]
    s.refresh_button.click()
    qtbot.waitUntil(lambda: s.table.rowCount() == 8 and s.loaded and not s.loading, timeout=8000)
    assert not s.table_message.isVisible() and s.cards["missing_buyer"].value_label.text() == "3"


def test_attention_error_shows_a_message_in_both_panels_and_the_table_still_loads(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[ATTENTION] = 500
    s = load(qtbot, make(env, proxy))
    for key in ("approval", "rfq"):
        assert s.messages[key].isVisible() and s.messages[key].text().startswith("Error: ") and not s.summaries[key].isVisible()
        assert not s.charts[key].isVisible() and s.charts[key].data() == []
    assert s.table.rowCount() == 8 and s.cards["missing_buyer"].value_label.text() == "3"
    del proxy.override[ATTENTION]
    s.refresh_button.click()
    qtbot.waitUntil(lambda: s.charts["approval"].data() != [] and not s.loading, timeout=8000)
    assert not s.messages["approval"].isVisible() and s.summaries["approval"].isVisible()


@pytest.mark.parametrize("path", [ATTENTION, FOLLOW_UP])
def test_an_ended_session_is_reported_to_the_window(qtbot, env, make, path):
    proxy = Proxy(env)
    proxy.override[path] = 401
    s = make(env, proxy)
    with qtbot.waitSignal(s.session_expired, timeout=8000):
        s.ensure_loaded()
    qtbot.waitUntil(lambda: not s.loading, timeout=8000)
    assert s.refresh_button.isEnabled()


def test_unexpected_response_is_an_error_not_guessed_data(qtbot, env, make):
    proxy = Proxy(env)
    proxy.override[ATTENTION] = lambda body: {**body, "approval": {"total": "many"}}
    s = load(qtbot, make(env, proxy))
    assert s.messages["approval"].isVisible() and s.charts["approval"].data() == []


def test_old_answers_never_replace_newer_ones(qtbot, env, make):
    s = load(qtbot, make(env))
    first_listing = s.proxy.env.client.get(FOLLOW_UP, headers=s.proxy.headers).json()
    from desktop.api import intelligence_models as im
    stale_data = im.parse_follow_up(first_listing, lambda url, rid: None)
    old_generation, old_table_generation = s._generation, s._table_generation
    s.select_rule("missing_buyer")
    qtbot.waitUntil(lambda: column(s, 0) == ["P004", "P013", "P014"], timeout=8000)
    s._table_ok(old_generation, old_table_generation, stale_data)                  # an answer to an older request arrives late
    s._table_failed(old_generation, old_table_generation, RuntimeError("late"))
    assert column(s, 0) == ["P004", "P013", "P014"] and not s.table_message.isVisible()
    stale_attention = am.parse_attention(raw(env, ATTENTION))
    s.invalidate()
    before = s.summaries["approval"].text()
    s._attention_ok(old_generation, stale_attention)
    s._attention_failed(old_generation, RuntimeError("late"))
    assert s.summaries["approval"].text() == before and not s.messages["approval"].isVisible()


def test_invalidate_discards_in_flight_answers(qtbot, env, make):
    import threading
    proxy = Proxy(env)
    gate = proxy.gate[FOLLOW_UP] = threading.Event()
    s = make(env, proxy)
    s.ensure_loaded()
    s.invalidate()
    gate.set()
    qtbot.wait(300)
    assert s.table.rowCount() == 0 and all(c.value_label.text() == "—" for c in s.cards.values()) and not s.loading


def test_a_refresh_during_loading_is_not_possible_and_loading_state_runs_only_while_loading(qtbot, env, make):
    import threading
    proxy = Proxy(env)
    gate = proxy.gate[ATTENTION] = threading.Event()
    s = make(env, proxy)
    s.ensure_loaded()
    assert s.loading and not s.refresh_button.isEnabled() and s.loading_state.isVisible() and s.loading_state.is_running
    gate.set()
    settled(qtbot, s)
    assert not s.loading_state.is_running and not s.loading_state.isVisible() and s.refresh_button.isEnabled()


# ======================================================================== no service, themes
def test_without_a_service_nothing_is_requested(qtbot):
    s = AttentionSection(theme.get_tokens("light"))
    qtbot.addWidget(s)
    s.ensure_loaded()
    s.reload()
    s.select_rule("missing_buyer")
    assert not s.connected and not s.loaded and s.status_label.text() == at.NOT_CONNECTED_TEXT and s.requests_started == 0


@THEMES
def test_both_themes_use_token_colours_and_restyle_in_place(qtbot, env, make, name):
    s = load(qtbot, make(env, name=name))
    t = theme.get_tokens(name)
    assert t["text_secondary"] in s.status_label.styleSheet() and s.charts["approval"].tokens is t
    other = theme.DARK if name == "light" else theme.LIGHT
    apply_theme_tree(s, other)
    assert s.charts["approval"].tokens is other and s.charts["rfq"].tokens is other
    assert other["text_secondary"] in s.status_label.styleSheet() and other["surface"] in s.cards["missing_buyer"].styleSheet()
    assert column(s, 0) == ORDER_OF_NUMBERS                                      # the data is untouched by a theme switch


def test_all_labels_are_plain_text(qtbot, env, make):
    s = load(qtbot, make(env))
    assert all(l.textFormat() == at.Qt.PlainText for l in s.findChildren(QLabel))
    assert all(isinstance(s.banners.itemAt(i).widget(), StateBanner) for i in range(s.banners.count()))


def test_no_hard_coded_colours_no_persistence_and_no_forbidden_calls():
    src = (ROOT / "desktop/ui/attention_section.py").read_text() + (ROOT / "desktop/api/attention_models.py").read_text()
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b", src)
    for banned in ("QSettings", "open(", "os.environ", "pickle", "sqlite3", "subprocess", "write_text"):
        assert banned not in src, banned
