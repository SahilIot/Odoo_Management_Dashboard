
from __future__ import annotations
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QMainWindow, QScrollArea, QStackedWidget, QVBoxLayout, QWidget
from desktop import navigation
from desktop.api.client import ApiClient
from desktop.api.models import CurrentUser
from desktop.ui.dashboard_cards import CardsDashboardPage
from desktop.ui.pages import DashboardPage
from desktop.ui.responsive import (WINDOW_DEFAULT_HEIGHT, WINDOW_DEFAULT_WIDTH, WINDOW_MIN_HEIGHT, WINDOW_MIN_WIDTH,
                                   rail_for_window_width)
from desktop.ui.shell import HeaderBar, NavPanel, Sidebar
from desktop.ui.sync_status import SyncIndicator, SyncMonitor
from desktop.ui.theme_manager import ThemeManager
from desktop.ui.widgets import apply_theme_tree
from desktop.workers import TaskRunner

PAGE_MARGIN = (16, 12, 16, 12)


class MainWindow(QMainWindow):
    logout_requested = Signal()
    session_expired = Signal()

    def __init__(self, user: CurrentUser, api: ApiClient, runner: TaskRunner, parent: QWidget | None = None,
                 theme: ThemeManager | None = None):
        super().__init__(parent)
        self.user = user
        self._api, self._runner = api, runner
        self.theme = theme if theme is not None else ThemeManager()
        tokens = self.theme.tokens
        self.setWindowTitle("Odoo Management Dashboard")
        self.setMinimumSize(WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT)
        self.resize(self._default_size())

        self.header = HeaderBar(tokens, f"{user.username}  |  {user.role_label}  |  Department: {user.department_label}",
                                self.theme.name)
        self.identity = self.header.identity
        self.logout_button = self.header.logout_button
        self._add_sync(tokens)

        self.sections = navigation.sections_for(user)
        self.operations = navigation.operations_for(user)
        self.sidebar = Sidebar(lambda: self.theme.tokens)
        self.operations_nav = Sidebar(lambda: self.theme.tokens, name="operations_nav", accessible_name="Operations") if self.operations else None
        for operation in self.operations:
            self.operations_nav.add_section(operation.title, operation.key)
        self._collapsed = False                                  # the reader's own choice for this session; narrow windows collapse anyway
        self.nav_panel = NavPanel(self.sidebar, tokens, operations=self.operations_nav)
        self.stack = QStackedWidget()
        self.pages: list[QWidget] = []
        for section in self.sections:
            page = self._build_page(section)
            self.pages.append(page)
            self.stack.addWidget(page)
            self.sidebar.add_section(section.title, section.key)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        right.addWidget(self.header)
        right.addWidget(self.stack, 1)
        root = QHBoxLayout()
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self.nav_panel)
        root.addLayout(right, 1)
        container = QWidget()
        container.setObjectName("shell_root")
        container.setAttribute(Qt.WA_StyledBackground, True)
        container.setLayout(root)
        self.setCentralWidget(container)

        # reading order for the keyboard: theme selector, Log out, navigation, then the page
        nav = [n for n in (self.sidebar, self.operations_nav, self.nav_panel.collapse_button) if n is not None]
        buttons = [self.header.theme_selector._buttons[k] for k in self.header.theme_selector.keys]
        chain = [*([self.sync_indicator] if self.sync_indicator is not None else []), *buttons, self.logout_button, *nav]
        for a, b in zip(chain, chain[1:]):
            QWidget.setTabOrder(a, b)

        self.sidebar.currentRowChanged.connect(self._show_page)
        self.sidebar.chosen.connect(self._go_home)
        self.nav_panel.collapse_clicked.connect(self._toggle_collapsed)
        if self.operations_nav is not None:
            self.operations_nav.currentRowChanged.connect(self._open_operation)
            self.operations_nav.chosen.connect(self._open_operation)
        self.logout_button.clicked.connect(self.logout_requested.emit)
        self.header.theme_selector.changed.connect(self.theme.set_theme)
        self.theme.theme_changed.connect(self._on_theme_changed)
        self._update_rail()
        self.sidebar.setCurrentRow(0)
        if self.sync_monitor is not None:
            self.sync_monitor.start()

    # the shared Odoo sync: only for users who see its data
    def _add_sync(self, tokens) -> None:
        self.sync_indicator = self.sync_monitor = None
        if not navigation.sees_cards(self.user):
            return
        self.sync_indicator = SyncIndicator(tokens)
        self.header.layout().insertWidget(self.header.layout().indexOf(self.header.theme_selector), self.sync_indicator, 0)
        self.sync_monitor = SyncMonitor(self._api, self._runner, self)
        self.sync_monitor.changed.connect(self._on_sync_status)
        self.sync_monitor.areas_changed.connect(self._on_areas_changed)
        self.sync_monitor.session_expired.connect(self.session_expired.emit)
        self.logout_button.clicked.connect(self.sync_monitor.stop)          # no heartbeat may cross the log-out

    def _on_sync_status(self, status: object, answer: str) -> None:
        self.sync_indicator.show_status(status, answer)
        for page in self._card_pages():
            page.show_sync(status)
            if status is not None:
                page.catch_up()

    def _ask_for_sync(self) -> None:
        """Refresh reads the stored data; it may also ask for the usual short update. While a list was never read completely, that request
        would mean a complete read, so it is not made."""
        status = self.sync_monitor.status
        if status is not None and status.last_success is not None:
            self.sync_monitor.request()

    def _on_areas_changed(self, areas: object) -> None:
        for page in self._card_pages():
            page.refresh_areas(areas)

    def _card_pages(self) -> list[CardsDashboardPage]:
        return [page for page in self.pages if isinstance(page, CardsDashboardPage)]

    # sizing 
    @staticmethod
    def _default_size() -> QSize:
        w, h = WINDOW_DEFAULT_WIDTH, WINDOW_DEFAULT_HEIGHT
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            w, h = min(w, int(avail.width() * 0.95)), min(h, int(avail.height() * 0.95))
        return QSize(max(WINDOW_MIN_WIDTH, w), max(WINDOW_MIN_HEIGHT, h))

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self.focusWidget() is None or self.focusWidget() is self.header.theme_selector._buttons[self.header.theme_selector.keys[0]]:
            self.stack.setFocusPolicy(Qt.ClickFocus)
            self.stack.setFocus()                        # start in the page, not with a focus ring on the theme selector

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_rail()

    def _update_rail(self) -> None:
        narrow = rail_for_window_width(self.width())
        self.nav_panel.collapse_button.setVisible(not narrow)    # a narrow window has no room for the full menu
        if (narrow or self._collapsed) != self.sidebar.rail:
            self.nav_panel.set_rail(narrow or self._collapsed)

    def _toggle_collapsed(self) -> None:
        self._collapsed = not self._collapsed
        self.nav_panel.set_rail(self._collapsed, animated=True)

    @property
    def rail_mode(self) -> bool:
        return self.sidebar.rail

    # theme 
    def _on_theme_changed(self, name: str) -> None:
        self.header.theme_selector.set_current(name)
        apply_theme_tree(self, self.theme.tokens)
        for nav in (self.sidebar, self.operations_nav):
            if nav is not None:
                nav.viewport().update()

    # pages 
    def _build_page(self, section: navigation.Section) -> QWidget:
        if navigation.sees_cards(self.user):
            page = CardsDashboardPage(self.theme.tokens, self._api, self._runner, username=self.user.username)
            page.view_changed.connect(self._on_view_changed)
            page.count_changed.connect(self._on_count_changed)
            page.session_expired.connect(self.session_expired.emit)
            page.sync_requested.connect(self._ask_for_sync)
            return page
        page = DashboardPage(self.user)
        self._pad(page)
        return page

    @staticmethod
    def _pad(page: QWidget) -> None:
        if not isinstance(page, QScrollArea):
            page.setContentsMargins(*PAGE_MARGIN)

    def _show_page(self, row: int) -> None:
        if 0 <= row < self.stack.count():
            self.stack.setCurrentIndex(row)
            self.header.set_title(self.sections[row].title)
            page = self.pages[row]
            if hasattr(page, "ensure_loaded"):
                page.ensure_loaded()

    # the four operations 
    def _go_home(self, row: int) -> None:
        page = self.pages[row] if 0 <= row < len(self.pages) else None
        if isinstance(page, CardsDashboardPage) and page.current_view != "home":
            page.show_home()

    def _open_operation(self, row: int) -> None:
        if 0 <= row < len(self.operations) and isinstance(self.pages[0], CardsDashboardPage) \
                and self.pages[0].current_view != self.operations[row].key:
            self.pages[0].open_detail(self.operations[row].key)

    def _on_view_changed(self, key: str) -> None:
        row = next((i for i, o in enumerate(self.operations) if o.key == key), -1)
        for nav, current in ((self.operations_nav, row), (self.sidebar, 0 if row < 0 else -1)):
            nav.blockSignals(True)
            if current < 0:
                nav.clearSelection()
                if nav is self.operations_nav:
                    nav.setCurrentRow(-1)
            else:
                nav.setCurrentRow(current)
                nav.item(current).setSelected(True)
            nav.blockSignals(False)
            nav.viewport().update()
        self.header.set_title(self.sections[0].title if row < 0 else self.operations[row].title)

    def _on_count_changed(self, key: str, count: object) -> None:
        for i, operation in enumerate(self.operations):
            if operation.key == key:
                self.operations_nav.set_count(i, count)

    def section_titles(self) -> list[str]:
        return [s.title for s in self.sections]

    def invalidate_pages(self) -> None:
        if self.sync_monitor is not None:
            self.sync_monitor.stop()
        for page in self.pages:
            if hasattr(page, "invalidate"):
                page.invalidate()

    def set_logout_enabled(self, enabled: bool) -> None:
        self.logout_button.setEnabled(enabled)