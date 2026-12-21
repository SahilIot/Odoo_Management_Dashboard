"""The Purchase Analytics page: a header and ONE section, "PO Receipt NEM — Delayed Orders". Offscreen Qt; nothing here is real Odoo data."""
import re
from pathlib import Path

import httpx
import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QLabel, QPushButton

from desktop.api.client import ApiClient
from desktop.api.models import CurrentUser
from desktop.ui import purchase_analytics_page as pa, responsive, theme
from desktop.ui.main_window import MainWindow
from desktop.ui.nem_delays_section import NemDelaysSection
from desktop.ui.purchase_analytics_page import PurchaseAnalyticsPage
from desktop.workers import TaskRunner
from tests.desktop.conftest import BASE, mock_client

ROOT = Path(__file__).resolve().parents[2]
THEMES = pytest.mark.parametrize("name", theme.THEME_NAMES)


def quiet_api(requests=None):
    """An API client whose service answers every request with 503 (recording it): enough to prove layout and request behaviour."""
    def handler(request):
        if requests is not None:
            requests.append(request)
        return httpx.Response(503, json={"detail": "unavailable"})
    api = ApiClient(BASE, http_client=mock_client(handler))
    api._set_token("synthetic-test-token")
    return api


def make_page(qtbot, name="light", width=1000, height=700):
    page = PurchaseAnalyticsPage(theme.get_tokens(name))
    qtbot.addWidget(page)
    page.resize(width, height)
    page.show()
    qtbot.wait(30)
    return page


def page_in_window(qtbot, width, height):
    runner = TaskRunner()
    api = quiet_api()
    user = CurrentUser(1, "admin.one", None, "administrator", None, True, None)
    w = MainWindow(user, api, runner)
    qtbot.addWidget(w)
    w.resize(width, height)
    w.show()
    w.sidebar.setCurrentRow(1)
    qtbot.waitUntil(lambda: w.pages[1].isVisible(), timeout=3000)
    qtbot.wait(30)
    return w, runner


def test_exact_texts(qtbot):
    assert pa.PAGE_TITLE == "Purchase Analytics"
    assert pa.ENVIRONMENT_LABEL == "Environment label: TEST (configured, not independently verified)."
    assert pa.CACHED_NOTE == "Cached from the last synchronisation, not a live Odoo query."
    page = make_page(qtbot)
    assert page.title_label.text() == "Purchase Analytics" and page.subtitle_label.text() == pa.CACHED_NOTE
    assert page.environment_label.text() == pa.ENVIRONMENT_LABEL
    assert page.accessibleName() == "Purchase Analytics" and "TEST" in page.environment_chip.accessibleName()


def test_the_page_has_only_the_nem_delays_section_and_no_other_sections_or_navigation(qtbot):
    page = make_page(qtbot)
    assert isinstance(page.receipts, NemDelaysSection)
    assert page.findChildren(NemDelaysSection) == [page.receipts]
    for gone in ("switcher", "sections", "attention", "suppliers", "follow_up", "orders", "scheduled", "passed", "older", "kpi_grid", "panel_grid"):
        assert not hasattr(page, gone), gone
    visible_buttons = [b.text() for b in page.findChildren(QPushButton)]
    assert set(visible_buttons) == {"Refresh", "Previous", "Next"}
    assert page.receipts.heading.text() == "PO Receipt NEM — Delayed Orders"


def test_without_a_service_nothing_is_loaded_or_invented(qtbot):
    page = make_page(qtbot)
    assert not page.receipts.connected and page.receipts.requests_started == 0 and page.loaded is False
    assert page.receipts.count_label.text() == "This section is not connected to the service."
    assert page.receipts.table.rowCount() == 0
    page.ensure_loaded()
    page.invalidate()
    assert page.receipts.requests_started == 0


def test_the_section_loads_once_when_the_page_is_first_shown(qtbot):
    requests = []
    runner = TaskRunner()
    try:
        page = PurchaseAnalyticsPage(theme.get_tokens("light"), quiet_api(requests), runner)
        qtbot.addWidget(page)
        page.show()
        assert requests == []                                   # building the page asks for nothing
        page.ensure_loaded()
        qtbot.waitUntil(lambda: page.receipts.loaded, timeout=5000)
        assert [r.url.path for r in requests] == ["/purchases/receipts/nem-delayed"] and all(r.method == "GET" for r in requests)
        page.ensure_loaded()
        qtbot.wait(50)
        assert len(requests) == 1
    finally:
        runner.shutdown()


def test_labels_are_plain_text(qtbot):
    from PySide6.QtCore import Qt
    page = make_page(qtbot)
    assert all(l.textFormat() == Qt.PlainText for l in page.findChildren(QLabel) if l.text())


@pytest.mark.parametrize("width,height,rail", [(780, 560, True), (899, 700, True), (900, 700, False), (1280, 800, False), (1920, 1000, False)])
def test_layout_at_the_approved_widths(qtbot, width, height, rail):
    w, runner = page_in_window(qtbot, width, height)
    try:
        page = w.pages[1]
        assert w.rail_mode is rail
        assert w.sidebar.width() == (responsive.RAIL_WIDTH if rail else responsive.SIDEBAR_WIDTH)
        assert not page.horizontalScrollBar().isVisible() and page.horizontalScrollBar().maximum() == 0
        vp = page.viewport()
        for widget in (page.receipts, page.environment_chip, page.title_label):
            left = widget.mapTo(vp, widget.rect().topLeft()).x()
            right = widget.mapTo(vp, widget.rect().topRight()).x()
            assert left >= 0 and right <= vp.width(), (widget, left, right, vp.width())
    finally:
        runner.shutdown()


def test_header_controls_stay_visible_at_the_minimum_size(qtbot):
    w, runner = page_in_window(qtbot, responsive.WINDOW_MIN_WIDTH, responsive.WINDOW_MIN_HEIGHT)
    try:
        h = w.header
        assert (w.minimumWidth(), w.minimumHeight()) == (780, 560)
        for widget in (h.theme_selector, h.logout_button, h.title_label):
            assert widget.isVisible() and widget.mapTo(w, widget.rect().topLeft()).x() >= 0
            assert widget.mapTo(w, widget.rect().topRight()).x() <= w.width()
    finally:
        runner.shutdown()


def test_main_window_builds_the_one_page_and_has_no_variant_switch(qtbot):
    from desktop.ui import main_window
    runner = TaskRunner()
    api = ApiClient(BASE, http_client=mock_client(lambda r: pytest.fail("no request expected before the page is shown")))
    user = CurrentUser(1, "admin.one", None, "administrator", None, True, None)
    try:
        w = MainWindow(user, api, runner)
        qtbot.addWidget(w)
        assert isinstance(w.pages[1], PurchaseAnalyticsPage) and w.pages[1].receipts._api is api
        assert not hasattr(main_window, "PURCHASE_PAGE_VARIANT")
    finally:
        runner.shutdown()


@THEMES
def test_the_page_is_painted_with_its_themes_colours(qtbot, name):
    t = theme.get_tokens(name)
    page = make_page(qtbot, name, 1280, 800)
    assert page.grab().toImage().pixelColor(2, 2) == QColor(t["bg"])
    assert page.environment_label.styleSheet().count(theme.state_colors(t, "info")[0]) == 1


def test_switching_theme_restyles_the_page_in_place(qtbot):
    from desktop.ui.widgets import apply_theme_tree
    page = make_page(qtbot, "light", 1000, 700)
    apply_theme_tree(page, theme.DARK)
    assert page.grab().toImage().pixelColor(2, 2) == QColor(theme.DARK["bg"])
    assert page.environment_label.text() == pa.ENVIRONMENT_LABEL


def test_the_page_source_has_no_colours_and_no_other_section_code():
    src = (ROOT / "desktop/ui/purchase_analytics_page.py").read_text()
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b", src)
    for gone in ("AttentionSection", "SupplierSection", "FollowUpSection", "OrdersSection", "SectionNav", "PLACEHOLDER"):
        assert gone not in src, gone
