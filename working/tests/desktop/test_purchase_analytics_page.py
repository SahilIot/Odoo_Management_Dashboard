"""Stage 7B.1b: the Purchase Analytics FRAME. It must show only clearly marked placeholders, make no requests, read no cached data and
reflow at the approved widths. Offscreen Qt; nothing here is real Odoo data."""
import ast
import re
from pathlib import Path

import httpx
import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QLabel, QPushButton

from desktop.api.client import ApiClient
from desktop.api.models import CurrentUser
from desktop.ui import main_window, purchase_analytics_page as pa, responsive, theme
from desktop.ui.main_window import MainWindow
from desktop.ui.purchase_analytics_page import PurchaseAnalyticsPage
from desktop.ui.theme_manager import ThemeManager
from desktop.workers import TaskRunner
from tests.desktop.conftest import BASE, mock_client

ROOT = Path(__file__).resolve().parents[2]
THEMES = pytest.mark.parametrize("name", theme.THEME_NAMES)


@pytest.fixture(autouse=True)
def analytics_variant(monkeypatch):
    """Every test here selects the Purchase Analytics page explicitly; none depends on the local ``PURCHASE_PAGE_VARIANT`` setting."""
    monkeypatch.setattr(main_window, "PURCHASE_PAGE_VARIANT", "analytics")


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
    qtbot.waitUntil(lambda: page.kpi_grid.column_count > 0, timeout=2000)
    return page


def texts(page):
    return [l.text() for l in page.findChildren(QLabel) if l.text()]


# ---- content ------------------------------------------------------------------------------------------------------------------------
def test_exact_texts(qtbot):
    assert pa.PAGE_TITLE == "Purchase Analytics"
    assert pa.ENVIRONMENT_LABEL == "Environment label: TEST (configured, not independently verified)."
    assert pa.CACHED_NOTE == "Cached from the last synchronisation, not a live Odoo query."
    page = make_page(qtbot)
    assert page.title_label.text() == "Purchase Analytics" and page.subtitle_label.text() == pa.CACHED_NOTE
    assert page.environment_label.text() == pa.ENVIRONMENT_LABEL
    assert page.accessibleName() == "Purchase Analytics" and "TEST" in page.environment_chip.accessibleName()


def test_the_attention_section_has_five_kpi_cards_and_three_panels_and_nothing_is_loaded_without_a_service(qtbot):
    page = make_page(qtbot)
    assert [c.title_label.text() for c in page.cards.values()] == [
        "Expected date passed", "Approval over 7 days", "RFQ over 14 days", "Missing expected delivery date", "Orders without assigned buyer"]
    assert [p.heading.title_label.text() for p in page.panels.values()] == [
        "Approval ageing (estimated)", "RFQ ageing (estimated)", "Orders needing attention"]
    for card in page.cards.values():
        assert card.value_label.text() == "—" and card.interactive              # a dash, never a zero, until data is loaded
    assert page.attention.status_label.text() == "This section is not connected to the service."
    assert not page.attention.refresh_button.isEnabled() and not page.attention.connected
    from desktop.ui.charts import ChartBase
    assert all(c.data() == [] for c in page.findChildren(ChartBase))            # no chart data was invented
    assert page.attention.table.rowCount() == 0 and page.attention.loaded is False


def test_the_four_section_switcher_and_the_three_placeholders(qtbot):
    page = make_page(qtbot)
    assert page.switcher.keys == ["attention", "suppliers", "follow_up", "orders"]
    assert [b.text() for b in page.switcher.findChildren(QPushButton)] == [
        "Purchase attention", "Supplier analysis", "Follow-up", "All purchase orders"]
    assert page.current_section == "attention" and page.sections["attention"].isVisible()
    for key, title in (("suppliers", "Supplier analysis"), ("follow_up", "Follow-up"), ("orders", "All purchase orders")):
        panel = page.sections[key]
        assert not panel.isVisible() and panel.heading.title_label.text() == title
        assert [l.text() for l in panel.findChildren(QLabel)].count(pa.PLACEHOLDER_NAME) == 1
        page.show_section(key)
        assert page.current_section == key and panel.isVisible() and not page.sections["attention"].isVisible()
        assert "Placeholder" in [l.text() for l in panel.findChildren(QLabel)] and not panel.findChildren(QPushButton)
    page.show_section("attention")
    assert page.sections["attention"].isVisible() and page.sections["orders"].isHidden()
    page.show_section("nonsense")
    assert page.current_section == "attention"


def test_labels_are_plain_text_and_the_page_has_the_interface_the_window_expects(qtbot):
    page = make_page(qtbot)
    assert all(l.textFormat() == Qt.PlainText for l in page.findChildren(QLabel))
    assert hasattr(page.session_expired, "connect") and page.ensure_loaded() is None and page.invalidate() is None


# ---- no data access ---------------------------------------------------------------------------------------------------------------------
def test_only_the_attention_section_module_talks_to_the_service_and_only_through_two_read_only_calls():
    page_src = (ROOT / "desktop/ui/purchase_analytics_page.py").read_text()
    for banned in ("httpx", "get_intelligence", "get_purchase", "list_purchases", "list_intelligence", ".submit("):
        assert banned not in page_src, banned
    section_src = (ROOT / "desktop/ui/attention_section.py").read_text()
    for banned in ("httpx", "get_purchase", "list_purchases", "get_intelligence_overview", "list_intelligence_suppliers",
                   "list_intelligence_late"):
        assert banned not in section_src, banned
    assert set(re.findall(r"self\._api\.(\w+)", section_src)) == {"get_intelligence_attention", "list_intelligence_follow_up"}
    for src in (page_src, section_src):
        assert not re.findall(r"#[0-9a-fA-F]{3,8}\b", src)                    # colours only from tokens


def test_selecting_the_page_makes_exactly_the_two_read_only_attention_requests_and_switching_themes_makes_none(qtbot):
    requests = []
    api = quiet_api(requests)
    runner = TaskRunner()
    try:
        theme_manager = ThemeManager()
        w = MainWindow(CurrentUser(1, "admin.one", None, "administrator", None, True, None), api, runner, theme=theme_manager)
        qtbot.addWidget(w)
        w.show()
        assert requests == []                                        # building the window and showing the dashboard asks for nothing
        w.sidebar.setCurrentRow(w.section_titles().index("Purchase"))
        assert isinstance(w.pages[1], PurchaseAnalyticsPage) and w.pages[1].attention.connected
        qtbot.waitUntil(lambda: len(requests) >= 2 and w.pages[1].loaded, timeout=5000)
        assert sorted(r.url.path for r in requests) == ["/purchases/intelligence/attention", "/purchases/intelligence/follow-up"]
        assert {r.method for r in requests} == {"GET"}
        count = len(requests)
        for name in ("dark", "light", "dark"):
            theme_manager.set_theme(name)
        w.sidebar.setCurrentRow(0)
        w.sidebar.setCurrentRow(w.section_titles().index("Purchase"))                  # coming back does not reload
        qtbot.wait(150)
        assert len(requests) == count
    finally:
        runner.shutdown()


# ---- responsive layout -------------------------------------------------------------------------------------------------------------------
def page_in_window(qtbot, width, height, name="light"):
    runner = TaskRunner()
    api = quiet_api()
    w = MainWindow(CurrentUser(1, "admin.one", None, "administrator", None, True, None), api, runner, theme=ThemeManager(name))
    qtbot.addWidget(w)
    w.resize(width, height)
    w.show()
    w.sidebar.setCurrentRow(1)
    qtbot.waitUntil(lambda: w.pages[1].kpi_grid.column_count > 0 and w.pages[1].isVisible(), timeout=3000)
    qtbot.wait(30)
    return w, runner


@pytest.mark.parametrize("width,height,rail,kpi_cols,panel_cols", [
    (780, 560, True, 3, 1), (899, 700, True, 3, 1), (900, 700, False, 3, 1), (1000, 700, False, 3, 1),
    (1280, 800, False, 5, 2), (1920, 1000, False, 5, 2)])
def test_layout_at_the_approved_widths(qtbot, width, height, rail, kpi_cols, panel_cols):
    w, runner = page_in_window(qtbot, width, height)
    try:
        page = w.pages[1]
        assert w.rail_mode is rail
        assert w.sidebar.width() == (responsive.RAIL_WIDTH if rail else responsive.SIDEBAR_WIDTH)
        assert page.kpi_grid.column_count == kpi_cols and page.panel_grid.column_count == panel_cols
        assert not page.horizontalScrollBar().isVisible() and page.horizontalScrollBar().maximum() == 0
        # every KPI card and panel lies inside the viewport horizontally: nothing is clipped
        vp = page.viewport()
        for widget in [*page.cards.values(), *page.panels.values(), page.environment_chip, page.title_label]:
            left = widget.mapTo(vp, widget.rect().topLeft()).x()
            right = widget.mapTo(vp, widget.rect().topRight()).x()
            assert left >= 0 and right <= vp.width(), (widget, left, right, vp.width())
        if kpi_cols == 3:
            rows = sorted({c.geometry().top() for c in page.cards.values()})
            assert len(rows) == 2 and [c.geometry().top() for c in page.cards.values()].count(rows[0]) == 3      # 3 + 2
        else:
            assert len({c.geometry().top() for c in page.cards.values()}) == 1                                      # one row of five
        approval, rfq, table = page.panels["approval"], page.panels["rfq"], page.panels["table"]
        if panel_cols == 2:
            assert approval.geometry().top() == rfq.geometry().top() and rfq.geometry().left() > approval.geometry().left()
        else:
            assert approval.geometry().left() == rfq.geometry().left() and rfq.geometry().top() > approval.geometry().top()
        assert table.mapTo(page.content, table.rect().topLeft()).y() > rfq.mapTo(page.content, rfq.rect().bottomLeft()).y() - 1
        assert table.width() >= approval.width()                                                          # the table uses the full width
    finally:
        runner.shutdown()


def test_content_is_capped_and_centred_at_1920(qtbot):
    w, runner = page_in_window(qtbot, 1920, 1000)
    try:
        page = w.pages[1]
        assert page.content.width() == responsive.CONTENT_MAX_WIDTH
        left = page.content.mapTo(page.viewport(), page.content.rect().topLeft()).x()
        right = page.viewport().width() - left - page.content.width()
        assert abs(left - right) <= 2 and left > responsive.PAGE_PADDING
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
        assert h.identity.text() == "admin.one  |  Administrator  |  Department: None"
        assert h.logout_button.width() >= h.logout_button.sizeHint().width()
    finally:
        runner.shutdown()


def test_columns_rule_never_goes_below_the_minimum_card_width():
    for width in range(100, 2200, 7):
        n = responsive.kpi_columns(width)
        assert 1 <= n <= 5 and (n == 1 or (width - (n - 1) * responsive.GRID_GAP) / n >= responsive.KPI_MIN_WIDTH)
    assert [responsive.kpi_columns(w) for w in (0, -5)] == [1, 1]
    assert responsive.panel_columns(959) == 1 and responsive.panel_columns(960) == 2
    assert responsive.rail_for_window_width(899) is True and responsive.rail_for_window_width(900) is False


# ---- both themes ---------------------------------------------------------------------------------------------------------------------------
@THEMES
def test_the_frame_is_painted_with_its_themes_colours(qtbot, name):
    t = theme.get_tokens(name)
    page = make_page(qtbot, name, 1280, 800)
    img = page.grab().toImage()
    assert img.pixelColor(2, 2) == QColor(t["bg"])                                              # page background
    card = next(iter(page.cards.values()))
    p = card.mapTo(page, card.rect().center())
    assert img.pixelColor(p.x(), card.mapTo(page, card.rect().topLeft()).y() + 4) == QColor(t["surface"])
    assert page.environment_label.styleSheet().count(theme.state_colors(t, "info")[0]) == 1


def test_switching_theme_restyles_the_page_in_place(qtbot):
    page = make_page(qtbot, "light", 1000, 700)
    from desktop.ui.widgets import apply_theme_tree
    apply_theme_tree(page, theme.DARK)
    assert page.grab().toImage().pixelColor(2, 2) == QColor(theme.DARK["bg"])
    assert theme.DARK["surface"] in next(iter(page.cards.values())).styleSheet()
    assert page.environment_label.text() == pa.ENVIRONMENT_LABEL


# ---- Stage 7A fallback ---------------------------------------------------------------------------------------------------------------------
def test_both_purchase_variants_build_and_unknown_variants_are_refused(qtbot, monkeypatch):
    from desktop.ui.purchase_intelligence_page import PurchaseIntelligencePage
    runner = TaskRunner()
    api = ApiClient(BASE, http_client=mock_client(lambda r: pytest.fail("no request expected before the page is shown")))
    user = CurrentUser(1, "admin.one", None, "administrator", None, True, None)
    try:
        assert main_window.PURCHASE_PAGE_VARIANTS == ("analytics", "stage7a")
        w = MainWindow(user, api, runner)
        qtbot.addWidget(w)
        assert isinstance(w.pages[1], PurchaseAnalyticsPage) and w.pages[1].attention._api is api
        monkeypatch.setattr(main_window, "PURCHASE_PAGE_VARIANT", "stage7a")
        w2 = MainWindow(user, api, runner)
        qtbot.addWidget(w2)
        assert isinstance(w2.pages[1], PurchaseIntelligencePage) and w2.pages[1]._api is api
        monkeypatch.setattr(main_window, "PURCHASE_PAGE_VARIANT", "bogus")
        with pytest.raises(ValueError):
            MainWindow(user, api, runner)
    finally:
        runner.shutdown()
