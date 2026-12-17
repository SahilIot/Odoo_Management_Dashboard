"""Main dashboard window: themed shell (sidebar, header), pages, logout."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QMainWindow, QScrollArea, QStackedWidget, QVBoxLayout, QWidget

from desktop import navigation
from desktop.api.client import ApiClient
from desktop.api.models import CurrentUser
from desktop.ui.purchase_analytics_page import PurchaseAnalyticsPage
from desktop.ui.purchase_intelligence import PurchaseWorkspace  # noqa: F401  (Stage 6B five-tab page, kept for rollback)
from desktop.ui.purchase_intelligence_page import PurchaseIntelligencePage
from desktop.ui.pages import DashboardPage, DepartmentsPage, PendingPage, UsersPage
from desktop.ui.responsive import (WINDOW_DEFAULT_HEIGHT, WINDOW_DEFAULT_WIDTH, WINDOW_MIN_HEIGHT, WINDOW_MIN_WIDTH,
                                   rail_for_window_width)
from desktop.ui.shell import HeaderBar, NavPanel, Sidebar
from desktop.ui.theme_manager import ThemeManager
from desktop.ui.widgets import apply_theme_tree
from desktop.workers import TaskRunner

# Which Purchase page the window builds: "analytics" (Stage 7B.1b frame) or "stage7a" (the working Stage 7A page, the fallback).
# Rollback to Stage 7A is changing this one value. The Stage 7A page keeps its own colours: use the Light theme with it.
PURCHASE_PAGE_VARIANT = "analytics"
PURCHASE_PAGE_VARIANTS = ("analytics", "stage7a")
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

        self.sections = navigation.sections_for(user)
        self.sidebar = Sidebar(lambda: self.theme.tokens)
        self.nav_panel = NavPanel(self.sidebar, tokens)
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
        buttons = [self.header.theme_selector._buttons[k] for k in self.header.theme_selector.keys]
        chain = [*buttons, self.logout_button, self.sidebar]
        for a, b in zip(chain, chain[1:]):
            QWidget.setTabOrder(a, b)

        self.sidebar.currentRowChanged.connect(self._show_page)
        self.logout_button.clicked.connect(self.logout_requested.emit)
        self.header.theme_selector.changed.connect(self.theme.set_theme)
        self.theme.theme_changed.connect(self._on_theme_changed)
        self._update_rail()
        self.sidebar.setCurrentRow(0)

    # ---- sizing ------------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _default_size() -> QSize:
        w, h = WINDOW_DEFAULT_WIDTH, WINDOW_DEFAULT_HEIGHT
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            w, h = min(w, int(avail.width() * 0.95)), min(h, int(avail.height() * 0.95))
        return QSize(max(WINDOW_MIN_WIDTH, w), max(WINDOW_MIN_HEIGHT, h))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_rail()

    def _update_rail(self) -> None:
        rail = rail_for_window_width(self.width())
        if rail != self.sidebar.rail:
            self.nav_panel.set_rail(rail)

    @property
    def rail_mode(self) -> bool:
        return self.sidebar.rail

    # ---- theme -------------------------------------------------------------------------------------------------------------------------
    def _on_theme_changed(self, name: str) -> None:
        self.header.theme_selector.set_current(name)
        apply_theme_tree(self, self.theme.tokens)
        self.sidebar.viewport().update()

    # ---- pages -------------------------------------------------------------------------------------------------------------------------
    def _build_purchase_page(self) -> QWidget:
        if PURCHASE_PAGE_VARIANT == "analytics":
            return PurchaseAnalyticsPage(self.theme.tokens, self._api, self._runner)
        if PURCHASE_PAGE_VARIANT == "stage7a":
            return PurchaseIntelligencePage(self._api, self._runner)      # Stage 7A fallback; older rollback: PurchaseWorkspace(self._api, self._runner)
        raise ValueError(f"unknown PURCHASE_PAGE_VARIANT {PURCHASE_PAGE_VARIANT!r}; expected one of {PURCHASE_PAGE_VARIANTS}")

    def _build_page(self, section: navigation.Section) -> QWidget:
        if section.kind == navigation.KIND_DASHBOARD:
            page = DashboardPage(self.user)
            self._pad(page)
            return page
        if section.kind == navigation.KIND_USERS:
            page = UsersPage(self._api, self._runner)
        elif section.kind == navigation.KIND_DEPARTMENTS:
            page = DepartmentsPage(self._api, self._runner)
        elif section.kind == navigation.KIND_DEPARTMENT and section.department == "PURCHASE":
            page = self._build_purchase_page()
        else:
            page = PendingPage(section.title)
            self._pad(page)
            return page
        self._pad(page)
        page.session_expired.connect(self.session_expired.emit)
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

    def section_titles(self) -> list[str]:
        return [s.title for s in self.sections]

    def invalidate_pages(self) -> None:
        for page in self.pages:
            if hasattr(page, "invalidate"):
                page.invalidate()

    def set_logout_enabled(self, enabled: bool) -> None:
        self.logout_button.setEnabled(enabled)
