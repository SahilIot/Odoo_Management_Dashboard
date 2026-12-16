"""Stage 7B.1b: the themed application shell: login window, sidebar (expanded and rail), header, theme selectors, keyboard use and the
existing pages in both themes. Offscreen Qt; the backend is the real app on temp SQLite with SYNTHETIC users (no Odoo, no network)."""
import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtCore import QModelIndex, QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QStyle, QStyleFactory, QStyleOptionViewItem, QTableWidget

from desktop.api.client import ApiClient
from desktop.api.models import CurrentUser
from desktop.ui import main_window, shell, theme
from desktop.ui.login_window import GENERIC_FAILURE, LoginWindow
from desktop.ui.main_window import MainWindow
from desktop.ui.responsive import RAIL_WIDTH, SIDEBAR_WIDTH
from desktop.ui.theme_manager import ThemeManager
from desktop.workers import TaskRunner
from tests.desktop.conftest import BASE, backend, creds, mock_client  # noqa: F401
import httpx
from tests.desktop.test_gui import make_controller, runner, select, sign_in  # noqa: F401  (fixtures are reused)

THEMES = pytest.mark.parametrize("name", theme.THEME_NAMES)


@pytest.fixture
def installed(qapp):
    """A manager installed on the shared QApplication for one test; the application is restored afterwards."""
    style, palette, sheet = qapp.style().objectName(), QPalette(qapp.palette()), qapp.styleSheet()
    manager = ThemeManager()
    manager.install(qapp)
    yield manager
    qapp.setStyleSheet(sheet)
    qapp.setPalette(palette)
    qapp.setStyle(QStyleFactory.create(style or QStyleFactory.keys()[0]))


def failing_api():
    return ApiClient(BASE, http_client=mock_client(lambda r: httpx.Response(401, json={"detail": "x"})))


def admin_user(name="admin.one"):
    return CurrentUser(1, name, None, "administrator", None, True, None)


def labels(widget):
    return [l.text() for l in widget.findChildren(QLabel) if l.text()]


# ---- login ----------------------------------------------------------------------------------------------------------------------------
@THEMES
def test_login_is_styled_in_both_themes(qtbot, installed, runner, name):
    installed.set_theme(name)
    t = theme.get_tokens(name)
    w = LoginWindow(failing_api(), runner, theme=installed)
    qtbot.addWidget(w)
    w.show()
    img = w.grab().toImage()
    assert img.pixelColor(3, 3) == QColor(t["bg"])                                   # window background
    cp = w.card.mapTo(w, w.card.rect().center())
    assert img.pixelColor(cp.x(), w.card.mapTo(w, QPoint(0, 0)).y() + 3) == QColor(t["surface"])
    bp = w.button.mapTo(w, QPoint(6, w.button.height() // 2))
    assert img.pixelColor(bp.x(), bp.y()) == QColor(t["button_primary_bg"])          # primary Sign in button
    assert w.button.property("variant") == "primary" and w.title.text() == "Sign in"
    assert (w.minimumWidth(), w.minimumHeight()) == (420, 480)
    assert {"Username", "Password"} <= set(labels(w)) and w.username_label.buddy() is w.username and w.password_label.buddy() is w.password
    assert w.password.echoMode() == w.password.EchoMode.Password and w.theme_selector.current == name
    assert all(l.textFormat() == Qt.PlainText for l in w.findChildren(QLabel))


def test_login_messages_have_text_a_kind_and_an_icon(qtbot, installed, runner):
    w = LoginWindow(failing_api(), runner, theme=installed)
    qtbot.addWidget(w)
    w.show()
    assert w.message.text() == "" and w.message_icon.isHidden()
    w.username.setText("someone")
    w.password.setText("wrong")
    w.button.click()
    qtbot.waitUntil(lambda: w.message.text() == GENERIC_FAILURE, timeout=5000)
    assert w.message.kind == "error" and w.message.property("kind") == "error" and not w.message_icon.isHidden()
    assert w.password.text() == "" and not w.busy
    w.reset("You have been signed out.")
    assert w.message.kind == "info" and w.message.text() == "You have been signed out." and not w.message_icon.isHidden()
    w.reset()
    assert w.message.text() == "" and w.message_icon.isHidden()
    w.button.click()                                                                 # empty fields: a hint, again with a cue
    assert w.message.kind == "error" and w.message.text() == "Enter your username and password." and not w.message_icon.isHidden()
    with pytest.raises(ValueError):
        w.message.set_kind("loud")


@THEMES
def test_login_message_colours_follow_the_theme(qtbot, installed, runner, name):
    installed.set_theme(name)
    t = theme.get_tokens(name)
    w = LoginWindow(failing_api(), runner, theme=installed)
    qtbot.addWidget(w)
    w.show()
    w.show_message("Signed out.")
    qtbot.wait(20)
    assert w.message.palette().color(QPalette.WindowText) == QColor(t["info"])
    w.message.set_kind("error")
    w.message.setText("Failed")
    qtbot.wait(20)
    assert w.message.palette().color(QPalette.WindowText) == QColor(t["overdue"])


# ---- sidebar and header ------------------------------------------------------------------------------------------------------------------
def make_window(qtbot, runner, width, height, name="light", user=None, manager=None):
    m = manager or ThemeManager(name)
    w = MainWindow(user or admin_user(), failing_api(), runner, theme=m)
    qtbot.addWidget(w)
    w.resize(width, height)
    w.show()
    qtbot.wait(20)
    return w


def test_sidebar_keeps_item_text_adds_icons_and_switches_between_expanded_and_rail(qtbot, runner):
    w = make_window(qtbot, runner, 1000, 700)
    titles = ["Dashboard", "Purchase", "Users", "Departments"]
    assert w.section_titles() == titles and [w.sidebar.item(i).text() for i in range(4)] == titles
    assert [w.sidebar.item(i).data(shell.ICON_ROLE) for i in range(4)] == ["dashboard", "purchase", "users", "departments"]
    assert type(w.sidebar).__mro__[1].__name__ == "QListWidget" and w.sidebar.objectName() == "sidebar"
    assert not w.rail_mode and w.sidebar.width() == SIDEBAR_WIDTH and w.nav_panel.width() == SIDEBAR_WIDTH and not w.nav_panel.brand_label.isHidden()
    w.resize(899, 700)
    qtbot.wait(20)
    assert w.rail_mode and w.sidebar.width() == RAIL_WIDTH and w.nav_panel.width() == RAIL_WIDTH and w.nav_panel.brand_label.isHidden()
    assert [w.sidebar.item(i).text() for i in range(4)] == titles                      # text is kept in rail mode ...
    assert [w.sidebar.item(i).toolTip() for i in range(4)] == titles                   # ... and is the tooltip
    w.resize(900, 700)
    qtbot.wait(20)
    assert not w.rail_mode and w.sidebar.width() == SIDEBAR_WIDTH
    assert w.sidebar.accessibleName() == "Main navigation"


def test_management_window_sidebar_icons_cover_every_department(qtbot, runner):
    w = MainWindow(CurrentUser(2, "mgr.one", None, "management", None, True, None), failing_api(), runner)
    qtbot.addWidget(w)
    assert [w.sidebar.item(i).text() for i in range(w.sidebar.count())] == ["Dashboard", "Purchase", "Project", "Maintenance", "Quality", "Helpdesk"]
    assert [w.sidebar.item(i).data(shell.ICON_ROLE) for i in range(6)] == ["dashboard", "purchase", "project", "maintenance", "quality", "helpdesk"]
    assert shell.icon_for_section("something-new") == "chevron_right"


def paint_row(delegate, tokens, state, rail=False, text="Purchase", icon="purchase", size=(208, 42)):
    img = QImage(*size, QImage.Format_ARGB32)
    img.fill(QColor(str(tokens["side_bg"])))
    from PySide6.QtGui import QStandardItem, QStandardItemModel
    model = QStandardItemModel()
    item = QStandardItem(text)
    item.setData(icon, shell.ICON_ROLE)
    model.appendRow(item)
    opt = QStyleOptionViewItem()
    opt.rect = QRect(0, 0, *size)
    opt.state = state
    delegate.rail = rail
    p = QPainter(img)
    delegate.paint(p, opt, model.index(0, 0))
    p.end()
    return img


@THEMES
def test_nav_row_states_hover_active_focus_disabled(qapp, name):
    t = theme.get_tokens(name)
    d = shell.NavDelegate(lambda: t)
    on = QStyle.State_Enabled
    idle = paint_row(d, t, on)
    hover = paint_row(d, t, on | QStyle.State_MouseOver)
    active = paint_row(d, t, on | QStyle.State_Selected)
    focus = paint_row(d, t, on | QStyle.State_HasFocus)
    disabled = paint_row(d, t, QStyle.State_None)
    side_bg, side_active, accent = QColor(t["side_bg"]), QColor(t["side_active"]), QColor(t["side_accent"])
    assert idle.pixelColor(150, 21) == side_bg and idle.pixelColor(10, 21) == side_bg                 # idle: nothing painted behind the row
    assert active.pixelColor(150, 21) == side_active and active.pixelColor(10, 21) == accent       # fill and the accent bar
    assert hover.pixelColor(150, 21) not in (side_bg, side_active) and hover.pixelColor(150, 21) != idle.pixelColor(150, 21)
    ring = [focus.pixelColor(x, 3) for x in range(20, 180)]
    assert accent in ring and accent not in [idle.pixelColor(x, 3) for x in range(20, 180)]       # keyboard focus ring
    assert disabled != idle                                                                      # dimmed icon and text
    icon_px = lambda img: [img.pixelColor(x, y) for x in range(14, 40) for y in range(8, 34)]
    assert max(c.red() + c.green() + c.blue() for c in icon_px(disabled)) < max(c.red() + c.green() + c.blue() for c in icon_px(idle))


@THEMES
def test_nav_text_only_in_expanded_mode(qapp, name):
    t = theme.get_tokens(name)
    d = shell.NavDelegate(lambda: t)
    expanded = paint_row(d, t, QStyle.State_Enabled, rail=False)
    rail = paint_row(d, t, QStyle.State_Enabled, rail=True, size=(64, 42))
    bg = QColor(str(t["side_bg"]))

    def ink(img, x0, x1):  # pixels that differ from the row background (antialiasing-safe, font-independent)
        return sum(img.pixelColor(x, y) != bg for x in range(x0, x1) for y in range(img.height()))

    text_left = 8 + 14 + 20 + 12  # row inset + icon pad + icon_md + gap (shell.py text_rect)
    assert ink(expanded, text_left, expanded.width() - 8) > 50  # label drawn (>= 223 measured even with thin fonts)
    assert ink(rail, 48, rail.width()) == 0  # nothing right of the 20 px icon in the 64 px rail
    blank = paint_row(d, t, QStyle.State_Enabled, rail=False, text="")
    assert ink(blank, text_left, blank.width() - 8) == 0  # control: the ink comes from the label
    d.rail = False
    assert d.sizeHint(QStyleOptionViewItem(), QModelIndex()).width() == SIDEBAR_WIDTH
    d.rail = True
    assert d.sizeHint(QStyleOptionViewItem(), QModelIndex()).width() == RAIL_WIDTH


@THEMES
def test_nav_colours_meet_contrast_in_every_state(name):
    t = theme.get_tokens(name)
    assert theme.contrast_ratio(t["side_accent"], t["side_active"]) >= 3.0              # active icon and focus ring on the active row
    assert theme.contrast_ratio(t["side_accent"], t["side_bg"]) >= 3.0
    assert theme.contrast_ratio(t["side_text"], t["side_active"]) >= 4.5 and theme.contrast_ratio(t["side_text"], t["side_bg"]) >= 4.5


def test_selecting_a_section_marks_it_active_and_moves_the_header_title(qtbot, runner):
    w = make_window(qtbot, runner, 1000, 700)
    t = theme.LIGHT
    assert w.header.title_label.text() == "Dashboard" and w.stack.currentIndex() == 0
    w.sidebar.setCurrentRow(2)
    qtbot.wait(20)
    assert w.header.title_label.text() == "Users" and w.stack.currentIndex() == 2 and w.sidebar.currentRow() == 2
    img = w.sidebar.viewport().grab().toImage()
    row = w.sidebar.visualItemRect(w.sidebar.item(2))
    assert img.pixelColor(row.center().x() + 40, row.center().y() - 12) == QColor(t["side_active"])
    assert img.pixelColor(row.left() + 8, row.center().y()) == QColor(t["side_accent"])


def test_keyboard_navigation_and_tab_order(qtbot, runner):
    w = make_window(qtbot, runner, 1000, 700)
    w.sidebar.setFocus()
    w.sidebar.setCurrentRow(0)
    qtbot.keyClick(w.sidebar, Qt.Key_Down)
    assert w.sidebar.currentRow() == 1 and w.stack.currentIndex() == 1
    qtbot.keyClick(w.sidebar, Qt.Key_Down)
    qtbot.keyClick(w.sidebar, Qt.Key_Up)
    assert w.sidebar.currentRow() == 1
    assert w.sidebar.focusPolicy() == Qt.StrongFocus
    sel = w.header.theme_selector
    buttons = [sel._buttons[k] for k in sel.keys]
    chain = [*buttons, w.logout_button, w.sidebar]
    for a, b in zip(chain, chain[1:]):
        assert a.nextInFocusChain() is b, (a, b)
    assert all(b.accessibleName() for b in buttons) and w.logout_button.accessibleName() == "Log out"
    qtbot.keyClick(buttons[0], Qt.Key_Right)                                          # arrow keys on the selector
    assert w.theme.name == "dark" and sel.current == "dark"
    qtbot.keyClick(sel._buttons["dark"], Qt.Key_Left)
    assert w.theme.name == "light"


def test_identity_text_is_exact_and_only_elided_visually(qtbot, runner):
    long_name = "a.very.long.username.that.cannot.possibly.fit.in.the.header@example.test"
    w = make_window(qtbot, runner, 780, 560, user=admin_user(long_name))
    full = f"{long_name}  |  Administrator  |  Department: None"
    assert w.identity.text() == full and w.identity.toolTip() == full and w.identity.is_elided()
    assert w.identity.textFormat() == Qt.PlainText
    for widget in (w.header.theme_selector, w.logout_button, w.header.title_label):               # nothing pushed out of view
        assert widget.isVisible() and widget.mapTo(w, widget.rect().topRight()).x() <= w.width()
    w2 = make_window(qtbot, runner, 1280, 800)
    assert w2.identity.text() == "admin.one  |  Administrator  |  Department: None" and not w2.identity.is_elided()


def test_logout_button_states(qtbot, runner):
    w = make_window(qtbot, runner, 1000, 700)
    got = []
    w.logout_requested.connect(lambda: got.append(1))
    w.logout_button.click()
    assert got == [1]
    w.set_logout_enabled(False)
    assert not w.logout_button.isEnabled()
    w.logout_button.click()
    qtbot.mouseClick(w.logout_button, Qt.LeftButton)
    assert got == [1]
    w.set_logout_enabled(True)
    w.logout_button.click()
    assert got == [1, 1]


def test_window_sizes(qtbot, runner):
    w = make_window(qtbot, runner, 1000, 700)
    assert (w.minimumWidth(), w.minimumHeight()) == (780, 560)
    d = main_window.MainWindow._default_size()
    assert 780 <= d.width() <= 1180 and 560 <= d.height() <= 720
    w.resize(300, 300)
    assert w.width() >= 780 and w.height() >= 560


# ---- theme selectors, session and existing pages ---------------------------------------------------------------------------------------------
def test_theme_selectors_stay_in_sync_and_the_choice_survives_logout_and_sign_in(qtbot, make_controller, backend, creds, installed):
    c = make_controller(backend.client)
    c.theme.set_theme("light")
    assert c.theme.name == "light" and c.login_window.theme_selector.current == "light"
    c.login_window.theme_selector.set_current("dark")                                  # chosen on the login screen
    assert c.theme.name == "dark"
    w = sign_in(qtbot, c, creds["admin"])
    assert w.header.theme_selector.current == "dark" and w.theme is c.theme
    w.header.theme_selector.set_current("light")                                       # changed in the main window
    assert c.theme.name == "light" and c.login_window.theme_selector.current == "light" and w.header.theme_selector.current == "light"
    c.theme.set_theme("dark")
    assert w.header.theme_selector.current == "dark" and c.login_window.theme_selector.current == "dark"
    w.logout_button.click()
    qtbot.waitUntil(lambda: c.login_window.isVisible() and c.main_window is None, timeout=8000)
    assert c.theme.name == "dark" and c.login_window.theme_selector.current == "dark"      # survives logout
    w2 = sign_in(qtbot, c, creds["management"])
    assert w2.header.theme_selector.current == "dark" and w2.theme.name == "dark"           # and the next sign-in
    assert ThemeManager().name == "light"                                                    # a new session starts in Light


@THEMES
def test_users_and_departments_pages_render_in_both_themes(qtbot, make_controller, backend, creds, installed, name):
    installed.set_theme(name)
    t = theme.get_tokens(name)
    c = make_controller(backend.client)
    c.theme = installed
    c.login_window.theme = installed
    w = sign_in(qtbot, c, creds["admin"])
    w.resize(1000, 700)
    for title, rows in (("Users", 7), ("Departments", 5)):
        page = select(w, title)
        qtbot.waitUntil(lambda: page.table.rowCount() == rows, timeout=8000)
        qtbot.wait(30)
        table = page.table
        vp = table.viewport().grab().toImage()
        assert vp.pixelColor(vp.width() - 4, vp.height() - 3) in (QColor(t["surface"]), QColor(t["surface_alt"]))   # table surface, not the OS default
        head = table.horizontalHeader().grab().toImage()
        assert head.pixelColor(3, 3) == QColor(t["surface"])
        assert page.title_label.font().pointSizeF() >= 18                                 # the QSS title size wins over the old setFont
        assert page.title_label.palette().color(QPalette.WindowText) == QColor(t["text"])
        assert page.refresh_button.isEnabled()
        assert all(l.textFormat() == Qt.PlainText for l in page.findChildren(QLabel))
    dash = select(w, "Dashboard")
    assert all(l.textFormat() == Qt.PlainText for l in dash.findChildren(QLabel))
    assert dash.findChild(QLabel, "page_title").palette().color(QPalette.WindowText) == QColor(t["text"])
    assert all(l.textFormat() == Qt.PlainText for l in w.findChildren(QLabel))
    assert all(l.textFormat() == Qt.PlainText for l in c.login_window.findChildren(QLabel))


def test_switching_themes_does_not_reload_or_request_anything(qtbot, make_controller, backend, creds, installed):
    c = make_controller(backend.client)
    w = sign_in(qtbot, c, creds["admin"])
    users = select(w, "Users")
    qtbot.waitUntil(lambda: users.table.rowCount() == 7 and users.loaded, timeout=8000)
    http = c.api._http
    real, calls = http.request, []
    http.request = lambda *a, **k: (calls.append(a[:2]), real(*a, **k))[1]
    pages_before, index_before, rows_before = list(w.pages), w.stack.currentIndex(), users.table.rowCount()
    try:
        for name in ("dark", "light", "dark", "light"):
            c.theme.set_theme(name)
        qtbot.wait(100)
        assert calls == []
        assert w.pages == pages_before and w.stack.currentIndex() == index_before and users.table.rowCount() == rows_before and users.loaded
    finally:
        http.request = real


def test_the_stage_7a_variant_still_builds_inside_the_themed_shell(qtbot, runner, monkeypatch):
    from desktop.ui.purchase_intelligence_page import PurchaseIntelligencePage
    monkeypatch.setattr(main_window, "PURCHASE_PAGE_VARIANT", "stage7a")
    w = make_window(qtbot, runner, 1000, 700)
    assert isinstance(w.pages[1], PurchaseIntelligencePage) and w.sidebar.item(1).text() == "Purchase"
