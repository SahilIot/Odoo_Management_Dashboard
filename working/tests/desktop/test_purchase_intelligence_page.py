"""Stage 7A desktop tests: the single-page Purchase Intelligence view (header, status strip, five KPI cards, reserved sections).
Offscreen Qt. The backend is the REAL FastAPI app on temp-file SQLite with SYNTHETIC orders, reached through an in-process proxy
(no Odoo, no network, no PostgreSQL). Nothing here is real Odoo data."""
import re
import threading
from datetime import timedelta
from pathlib import Path

import httpx as page_module_httpx
import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtWidgets import QAbstractItemView, QLabel, QPushButton, QScrollArea, QTabWidget, QTableWidget
from sqlalchemy.orm import Session

from app.models.sync import SyncRun
from desktop.api.client import ApiClient
from desktop.ui import purchase_intelligence_page as page_module
from desktop.ui.purchase_intelligence_page import ENVIRONMENT_LABEL, PurchaseIntelligencePage
from desktop.workers import TaskRunner
from tests.auth_support import T0, MGMT_PW, fast_hasher  # noqa: F401
from tests.desktop.conftest import BASE
from tests.desktop.intelligence_support import INTEL, Proxy, meta_patch
from tests.purchase_support import PurchaseEnv
from tests.test_purchase_intelligence import ROWS

ROOT = Path(__file__).resolve().parents[2]
OVERVIEW, SYNC = INTEL + "/overview", "/purchases/sync-status"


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
    def factory(env, proxy=None):
        proxy = proxy or Proxy(env)
        api = ApiClient(BASE, http_client=proxy.http())
        api._set_token("synthetic-test-token")
        page = PurchaseIntelligencePage(api, runner)
        qtbot.addWidget(page)
        page.proxy = proxy
        return page
    return factory


def done(qtbot, page):
    qtbot.waitUntil(lambda: page.requests_started >= 1 and not page.loading and page.progress.isHidden(), timeout=8000)
    return page


def shown(qtbot, page):
    page.ensure_loaded()
    return done(qtbot, page)


def add_run(env, status="success", minutes_ago=5, seen=14):
    with Session(env.engine) as s:
        s.add(SyncRun(source_environment="TEST", model="purchase.order", mode="full", status=status,
                      started_at=T0 - timedelta(minutes=minutes_ago + 5), finished_at=T0 - timedelta(minutes=minutes_ago),
                      records_seen=seen))
        s.commit()


def sync_body(state, *, success=True, code=None, seen=14):
    attempt = {"status": "running" if state == "interrupted" else state, "mode": "full", "started_at": "2026-12-14T09:50:00Z",
               "finished_at": None if state in ("running", "interrupted") else "2026-12-14T09:55:00Z", "records_seen": seen,
               "error_code": code}
    return {"state": state, "stale_after_seconds": 3600, "latest_attempt": None if state == "never_synced" else attempt,
            "last_success": {"mode": "full", "started_at": "2026-12-14T09:50:00Z", "finished_at": "2026-12-14T09:55:00Z",
                             "records_seen": seen} if success else None}


def chips(page):
    return {k: v.text() for k, v in page.chips.items()}


def all_text(widget) -> str:
    texts = [w.text() for w in widget.findChildren(QLabel)] + [b.text() for b in widget.findChildren(QPushButton)]
    return "\n".join(texts)


# ======================================================================== layout
def test_the_page_is_one_scroll_area_with_no_tabs(qtbot, env, make):
    page = make(env)
    assert isinstance(page, QScrollArea) and page.widgetResizable()
    assert page.findChildren(QTabWidget) == []
    assert page.findChildren(QTableWidget) == [] and page.findChildren(QAbstractItemView) == []   # no order tables in 7A


def test_header_status_strip_five_kpi_cards_and_four_reserved_sections_exist(qtbot, env, make):
    page = make(env)
    assert page.title_label.text() == "Purchase Intelligence"
    assert page.subtitle_label.text() == "Cached from the last synchronisation, not a live Odoo query."
    assert page.refresh_button.text() == "Refresh"
    assert list(page.chips) == ["sync", "last_success", "cache_age", "orders", "records_seen", "completeness"]
    assert page.findChild(object, "status_strip") is not None
    assert [page.findChild(QLabel, f"kpi_{k}_title").text() for k in ("total", "open", "passed", "missing_date", "unassigned")] == [
        "Total purchase orders", "Open purchase orders", "Expected date passed — receipt status unknown",
        "Missing expected delivery date", "Orders without assigned buyer"]
    assert [page.findChild(QLabel, f"section_{k}_title").text() for k in ("attention", "suppliers", "follow_up", "orders")] == [
        "Purchase attention required", "Supplier analysis", "Follow-up", "All purchase orders"]
    for key in ("attention", "suppliers", "follow_up", "orders"):
        assert page.findChild(QLabel, f"section_{key}_note").text() == "Available in a later stage (7B / 7C)."


def test_the_kpi_cards_are_in_one_row_and_the_sections_are_laid_out_as_specified(qtbot, env, make):
    page = make(env)
    page.resize(1200, 800)
    page.show()
    qtbot.waitExposed(page)
    cards = [page.findChild(object, f"kpi_{k}") for k in ("total", "open", "passed", "missing_date", "unassigned")]
    tops = {c.mapTo(page.widget(), c.rect().topLeft()).y() for c in cards}
    assert len(tops) == 1                                                       # one row
    xs = [c.mapTo(page.widget(), c.rect().topLeft()).x() for c in cards]
    assert xs == sorted(xs)
    pos = {k: page.sections[k].mapTo(page.widget(), page.sections[k].rect().topLeft()) for k in page.sections}
    assert pos["attention"].y() == pos["suppliers"].y() and pos["attention"].x() < pos["suppliers"].x()    # side by side
    assert pos["follow_up"].y() > pos["attention"].y() and pos["orders"].y() > pos["follow_up"].y()        # below, in order
    assert pos["attention"].y() > max(c.mapTo(page.widget(), c.rect().bottomLeft()).y() for c in cards) - 1


def test_the_cards_are_not_clickable_and_the_only_button_is_refresh(qtbot, env, make):
    page = make(env)
    assert [b.text() for b in page.findChildren(QPushButton)] == ["Refresh"]
    shown(qtbot, page)
    before = len(page.proxy.requests)
    for key in ("total", "open", "passed", "missing_date", "unassigned"):
        qtbot.mouseClick(page.findChild(object, f"kpi_{key}"), page_module.Qt.LeftButton)
    qtbot.wait(100)
    assert len(page.proxy.requests) == before                                  # clicking a card does nothing in 7A


# ======================================================================== honest labelling
def test_the_exact_environment_label_is_shown_and_nothing_claims_verification(qtbot, env, make):
    page = make(env)
    shown(qtbot, page)
    assert ENVIRONMENT_LABEL == "Environment label: TEST (configured, not independently verified)."
    assert page.environment_label.text() == "Environment label: TEST (configured, not independently verified)."
    text = all_text(page).lower()
    assert "verified from" not in text and "confirmed from" not in text and "newera_staging" not in text
    assert "192.168" not in text and "8080" not in text and "http" not in text and "odoo.example" not in text
    assert "cached odoo test data" not in text                                  # the backend sentence lacks the caveat; it is not shown


def test_no_odoo_address_or_database_name_in_the_page_source():
    code = re.sub(r'"""[\s\S]*?"""', "", (ROOT / "desktop/ui/purchase_intelligence_page.py").read_text())
    for banned in ("192.168", "8080", "newera_staging", "odoo.example", "xmlrpc", "psycopg", "sqlalchemy", "os.environ", "getenv", "password",
                   "import requests", "http"):
        assert banned not in code, banned
    assert not re.search(r"^\s*(from|import)\s+app(\.|\s|$)", code, re.M)


# ======================================================================== values
def test_kpi_values_equal_the_backend_values(qtbot, env, make):
    add_run(env)
    page = make(env)
    shown(qtbot, page)
    body = env.get(INTEL + "/overview").json()
    c = page.cards
    assert c["total"][0].text() == f"{body['total']:,}" and body["total"] == 14
    assert c["open"][0].text() == f"{body['open']:,}"
    assert c["passed"][0].text() == f"{body['expected_date_passed']['count']:,}"
    assert c["missing_date"][0].text() == f"{body['missing_expected_date']['all']:,}"
    assert c["unassigned"][0].text() == f"{body['unassigned_buyer']['all']:,}"


def test_missing_date_and_no_buyer_show_the_all_orders_count_with_the_open_count_as_sub_line(qtbot, env, make):
    page = make(env)
    shown(qtbot, page)
    body = env.get(INTEL + "/overview").json()
    miss, un = body["missing_expected_date"], body["unassigned_buyer"]
    assert page.cards["missing_date"][0].text() == f"{miss['all']:,}" and page.cards["missing_date"][1].text() == f"open orders: {miss['open']:,}"
    assert page.cards["unassigned"][0].text() == f"{un['all']:,}" and page.cards["unassigned"][1].text() == f"open orders: {un['open']:,}"


def test_the_desktop_does_not_recalculate_counts(qtbot, env, make):
    page = make(env)

    def doctor(body):                                   # impossible but distinctive values: the UI must show exactly what the backend says
        body["total"], body["open"] = 777, 555
        body["unassigned_buyer"].update({"all": 99, "open": 88})
        body["missing_expected_date"].update({"all": 66, "open": 44})
        body["expected_date_passed"]["count"] = 33
        return body

    page.proxy.override[OVERVIEW] = doctor
    shown(qtbot, page)
    assert [page.cards[k][0].text() for k in ("total", "open", "unassigned", "missing_date", "passed")] == ["777", "555", "99", "66", "33"]
    assert page.cards["unassigned"][1].text() == "open orders: 88" and page.cards["missing_date"][1].text() == "open orders: 44"


def test_sync_status_last_success_cache_age_and_record_counts(qtbot, env, make):
    add_run(env, minutes_ago=5, seen=14)
    page = make(env)
    shown(qtbot, page)
    got = chips(page)
    assert got["sync"] == "Success"
    assert got["last_success"] == "2026-12-14 15:25"                           # 09:55 UTC shown in IST (+05:30)
    assert got["orders"] == "14" and got["records_seen"] == "14"
    assert got["completeness"] == "Complete" and re.fullmatch(r"\d+ s \((fresh|hit|stale)\)", got["cache_age"])
    assert page.status.text() == "" and page.warning.isHidden()


def test_cache_age_comes_from_the_backend_value(qtbot, env, make):
    add_run(env)
    page = make(env)
    page.proxy.override[OVERVIEW] = meta_patch(cache={"state": "hit", "age_seconds": 300})
    shown(qtbot, page)
    assert page.chips["cache_age"].text() == "5 min (hit)"


@pytest.mark.parametrize("state,label,colour", [("success", "Success", page_module.GREEN), ("running", "Running", page_module.AMBER),
                                                ("partial", "Partial", page_module.AMBER), ("never_synced", "Never synced", page_module.AMBER),
                                                ("failed", "Failed", page_module.RED), ("interrupted", "Interrupted", page_module.RED)])
def test_the_sync_status_badge_text_and_colour(qtbot, env, make, state, label, colour):
    page = make(env)
    page.proxy.override[SYNC] = sync_body(state, success=state != "never_synced", code="timeout" if state == "failed" else None)
    shown(qtbot, page)
    assert page.chips["sync"].text() == label and colour in page.chips["sync"].styleSheet()


def test_never_synced_is_shown_honestly(qtbot, env, make):
    page = make(env)                                                         # no sync run recorded at all
    shown(qtbot, page)
    got = chips(page)
    assert got["sync"] == "Never synced" and got["last_success"] == "Never" and got["records_seen"] == "-"
    assert "No synchronisation has been recorded" in page.warning.text() and not page.warning.isHidden()


def test_a_failed_latest_sync_with_an_earlier_success_shows_both_without_inventing_values(qtbot, env, make):
    page = make(env)
    body = sync_body("failed", success=True, code="timeout", seen=9)
    body["latest_attempt"]["records_seen"] = 3
    page.proxy.override[SYNC] = body
    shown(qtbot, page)
    assert page.chips["sync"].text() == "Failed" and page.chips["records_seen"].text() == "9"          # the LAST SUCCESS count, not the failed run's


def test_complete_state(qtbot, env, make):
    add_run(env)
    page = make(env)
    shown(qtbot, page)
    assert page.chips["completeness"].text() == "Complete" and page_module.GREEN in page.chips["completeness"].styleSheet()
    assert page.warning.isHidden()


def test_truncated_state_shows_the_limit_and_the_reason(qtbot, env, make):
    add_run(env)
    page = make(env)
    page.proxy.override[OVERVIEW] = meta_patch(truncated=True, record_limit=50000, complete=False, incomplete_reasons=["record_limit_reached"])
    shown(qtbot, page)
    assert page.chips["completeness"].text() == "Incomplete / truncated at 50,000"
    assert page_module.RED in page.chips["completeness"].styleSheet()
    assert not page.warning.isHidden() and "display limit of 50,000" in page.warning.text() and "partial" in page.warning.text()


def test_incomplete_but_not_truncated_state(qtbot, env, make):
    add_run(env)
    page = make(env)
    page.proxy.override[OVERVIEW] = meta_patch(complete=False, incomplete_reasons=["sync_partial"])
    shown(qtbot, page)
    assert page.chips["completeness"].text() == "Incomplete / truncated"
    assert "incomplete (a limit was reached)" in page.warning.text()


def test_stale_cache_is_announced(qtbot, env, make):
    add_run(env)
    page = make(env)
    page.proxy.override[OVERVIEW] = meta_patch(complete=False, incomplete_reasons=["stale_cache_database_unavailable"],
                                               cache={"state": "stale", "stale": True, "stale_reason": "database_unavailable", "age_seconds": 300})
    shown(qtbot, page)
    assert "earlier cached result" in page.warning.text() and page.chips["cache_age"].text() == "5 min (stale)"


def test_a_stale_cache_without_a_reason_text_still_warns(qtbot, env, make):
    add_run(env)
    page = make(env)
    page.proxy.override[OVERVIEW] = meta_patch(cache={"state": "stale", "stale": True, "stale_reason": "x", "age_seconds": 30})
    shown(qtbot, page)
    assert "stale" in page.warning.text() and not page.warning.isHidden()


# ======================================================================== loading, error, session
def test_loading_state_is_shown_while_the_requests_are_pending_and_the_gui_is_not_blocked(qtbot, env, make):
    page = make(env)
    gate = page.proxy.gate[OVERVIEW] = threading.Event()
    page.ensure_loaded()
    assert page.loading and page.status.text() == "Loading..." and not page.progress.isHidden() and not page.refresh_button.isEnabled()
    qtbot.wait(150)                                                          # the event loop runs; the request waits for the gate
    assert page.loading and page.cards["total"][0].text() == "-"
    gate.set()
    done(qtbot, page)
    assert page.cards["total"][0].text() == "14" and page.refresh_button.isEnabled() and page.status.text() == ""


def test_the_requests_run_on_worker_threads_not_the_gui_thread(qtbot, env, make):
    page = make(env)
    shown(qtbot, page)
    assert page.proxy.threads and threading.current_thread().name not in page.proxy.threads
    assert page._runner is not None and page._runner.pending == 0


def test_an_error_clears_old_figures_and_refresh_recovers(qtbot, env, make):
    add_run(env)
    page = make(env)
    shown(qtbot, page)
    assert page.cards["total"][0].text() == "14"
    page.proxy.override[OVERVIEW] = 503
    page.refresh_button.click()
    qtbot.waitUntil(lambda: page.status.text().startswith("Error:") and not page.loading, timeout=8000)
    assert page.cards["total"][0].text() == "-" and page.chips["orders"].text() == "-" and "Use Refresh" in page.status.text()
    del page.proxy.override[OVERVIEW]
    page.refresh_button.click()
    qtbot.waitUntil(lambda: page.cards["total"][0].text() == "14" and not page.loading, timeout=8000)
    assert page.status.text() == ""


def test_a_permission_error_is_shown_not_hidden(qtbot, env, make):
    page = make(env)
    page.proxy.override[OVERVIEW] = 403
    shown(qtbot, page)
    assert page.status.text().startswith("Error:") and page.cards["total"][0].text() == "-"


def test_an_unexpected_response_is_an_error_not_guessed_data(qtbot, env, make):
    page = make(env)
    page.proxy.override[OVERVIEW] = lambda body: {k: v for k, v in body.items() if k != "total"}
    shown(qtbot, page)
    assert page.status.text().startswith("Error:") and page.cards["total"][0].text() == "-"


def test_a_sync_status_failure_leaves_the_overview_visible_and_says_the_status_is_unavailable(qtbot, env, make):
    add_run(env)
    page = make(env)
    page.proxy.override[SYNC] = 503
    shown(qtbot, page)
    got = chips(page)
    assert page.cards["total"][0].text() == "14" and got["last_success"] == "Unavailable" and got["records_seen"] == "Unavailable"
    assert "Status information could not be loaded" in page.status.text()


@pytest.mark.parametrize("path", [OVERVIEW, SYNC])
def test_an_expired_session_uses_the_existing_sign_in_behaviour(qtbot, env, make, path):
    page = make(env)
    page.proxy.override[path] = 401
    with qtbot.waitSignal(page.session_expired, timeout=8000):
        page.ensure_loaded()
    done(qtbot, page)
    assert page._api.is_authenticated is False


# ======================================================================== requests
def test_exactly_one_request_to_each_endpoint_per_load_and_one_more_each_on_refresh(qtbot, env, make):
    page = make(env)
    shown(qtbot, page)
    assert page.proxy.count(OVERVIEW) == 1 and page.proxy.count(SYNC) == 1 and len(page.proxy.requests) == 2
    page.refresh_button.click()
    qtbot.waitUntil(lambda: page.proxy.count(OVERVIEW) == 2 and not page.loading, timeout=8000)
    assert page.proxy.count(SYNC) == 2 and len(page.proxy.requests) == 4
    assert page.requests_started == 2 and set(page.proxy.methods) == {"GET"}


def test_it_loads_on_first_show_and_not_again_when_shown_again(qtbot, env, make):
    page = make(env)
    assert page.proxy.requests == []                                         # nothing before it is shown
    shown(qtbot, page)
    for _ in range(5):
        page.ensure_loaded()
        page.hide()
        page.show()
    qtbot.wait(150)
    assert len(page.proxy.requests) == 2
    page.ensure_loaded()                                                      # still loaded; no extra requests
    assert len(page.proxy.requests) == 2


def test_no_second_load_starts_while_one_is_running(qtbot, env, make):
    page = make(env)
    gate = page.proxy.gate[OVERVIEW] = threading.Event()
    page.ensure_loaded()
    page.ensure_loaded()
    page.ensure_loaded()
    gate.set()
    done(qtbot, page)
    assert page.requests_started == 1 and len(page.proxy.requests) == 2


def test_the_page_only_uses_the_two_approved_read_only_endpoints(qtbot, env, make):
    page = make(env)
    shown(qtbot, page)
    page.refresh_button.click()
    qtbot.waitUntil(lambda: page.proxy.count(OVERVIEW) == 2 and not page.loading, timeout=8000)
    assert {p for p, _ in page.proxy.requests} == {OVERVIEW, SYNC} and set(page.proxy.methods) == {"GET"}


class SlowFirstOverview(Proxy):
    """The first overview request is held until ``release`` is set and answers total=111; later ones answer at once with total=222."""

    def __init__(self, env):
        super().__init__(env)
        self.release = threading.Event()
        self.seen = 0

    def __call__(self, request):
        slow = False
        if request.url.path == OVERVIEW:
            with self.lock:
                self.seen += 1
                slow = self.seen == 1
        if slow:
            self.release.wait(8)
        response = super().__call__(request)
        if request.url.path != OVERVIEW:
            return response
        body = response.json()
        body["total"] = 111 if slow else 222
        return page_module_httpx.Response(200, json=body)


def test_an_older_response_never_overwrites_newer_data(qtbot, env, make):
    proxy = SlowFirstOverview(env)
    page = make(env, proxy)
    page.ensure_loaded()                                                       # request A: slow
    qtbot.waitUntil(lambda: proxy.seen == 1, timeout=8000)
    page.reload()                                                              # the user pressed Refresh: request B answers at once
    qtbot.waitUntil(lambda: page.cards["total"][0].text() == "222" and not page.loading, timeout=8000)
    proxy.release.set()                                                        # now the OLD response arrives
    qtbot.waitUntil(lambda: proxy.count(OVERVIEW) == 2 and runner_idle(page), timeout=8000)
    qtbot.wait(200)
    assert page.cards["total"][0].text() == "222" and page.chips["orders"].text() == "222"


def runner_idle(page) -> bool:
    return page._runner.pending == 0


def test_a_response_arriving_after_the_page_was_invalidated_is_dropped(qtbot, env, make):
    page = make(env)
    gate = page.proxy.gate[OVERVIEW] = threading.Event()
    page.ensure_loaded()
    page.invalidate()                                                          # signed out / page discarded meanwhile
    gate.set()
    qtbot.wait(300)
    assert page.loaded is False and page.cards["total"][0].text() == "-"


# ======================================================================== plain text, read-only
def test_all_text_is_plain_text_and_data_is_never_markup(qtbot, env, make):
    add_run(env)
    page = make(env)
    shown(qtbot, page)
    labels = page.findChildren(QLabel)
    assert labels and all(label.textFormat() == page_module.Qt.PlainText for label in labels)


def test_error_text_from_the_backend_is_not_interpreted_as_markup(qtbot, env, make):
    page = make(env)
    page.proxy.override[OVERVIEW] = 503
    shown(qtbot, page)
    assert page.status.textFormat() == page_module.Qt.PlainText


def test_the_page_has_no_write_methods_and_no_edit_controls(qtbot, env, make):
    page = make(env)
    shown(qtbot, page)
    assert {b.text() for b in page.findChildren(QPushButton)} == {"Refresh"}
    src = (ROOT / "desktop/ui/purchase_intelligence_page.py").read_text()
    used = set(re.findall(r"self\._api\.(\w+)", src))
    assert used == {"get_intelligence_overview", "get_purchase_sync_status"}      # the only API calls: two read-only GETs
    for write in (".post(", ".put(", ".patch(", ".delete(", "sync_now", "run_sync"):
        assert write not in src, write


def test_the_main_window_builds_the_new_page_for_purchase_and_keeps_the_old_workspace_importable():
    text = (ROOT / "desktop/ui/main_window.py").read_text()
    assert "PurchaseIntelligencePage(self._api, self._runner)" in text
    from desktop.ui.purchase_intelligence import PurchaseWorkspace          # intact for rollback
    assert PurchaseWorkspace is not None
