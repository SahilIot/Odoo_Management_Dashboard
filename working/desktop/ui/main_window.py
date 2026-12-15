"""Main dashboard window: sidebar navigation, identity header, pages, logout."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (QHBoxLayout, QListWidget, QMainWindow, QPushButton, QStackedWidget, QVBoxLayout, QWidget)

from desktop import navigation
from desktop.api.client import ApiClient
from desktop.api.models import CurrentUser
from desktop.ui.purchase_page import PurchaseDashboardPage
from desktop.ui.pages import DashboardPage, DepartmentsPage, PendingPage, UsersPage, plain_label
from desktop.workers import TaskRunner


class MainWindow(QMainWindow):
    logout_requested = Signal()
    session_expired = Signal()

    def __init__(self, user: CurrentUser, api: ApiClient, runner: TaskRunner, parent: QWidget | None = None):
        super().__init__(parent)
        self.user = user
        self._api, self._runner = api, runner
        self.setWindowTitle("Odoo Management Dashboard")
        self.resize(1000, 640)

        self.identity = plain_label(f"{user.username}  |  {user.role_label}  |  Department: {user.department_label}",
                                    object_name="identity_header")
        self.logout_button = QPushButton("Log out")
        self.logout_button.setObjectName("logout_button")
        header = QHBoxLayout()
        header.addWidget(self.identity, 1)
        header.addWidget(self.logout_button)

        self.sections = navigation.sections_for(user)
        self.sidebar = QListWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(200)
        self.stack = QStackedWidget()
        self.pages: list[QWidget] = []
        for section in self.sections:
            page = self._build_page(section)
            self.pages.append(page)
            self.stack.addWidget(page)
            self.sidebar.addItem(section.title)

        body = QHBoxLayout()
        body.addWidget(self.sidebar)
        body.addWidget(self.stack, 1)
        root = QVBoxLayout()
        root.addLayout(header)
        root.addLayout(body, 1)
        container = QWidget()
        container.setLayout(root)
        self.setCentralWidget(container)

        self.sidebar.currentRowChanged.connect(self._show_page)
        self.logout_button.clicked.connect(self.logout_requested.emit)
        self.sidebar.setCurrentRow(0)

    def _build_page(self, section: navigation.Section) -> QWidget:
        if section.kind == navigation.KIND_DASHBOARD:
            return DashboardPage(self.user)
        if section.kind == navigation.KIND_USERS:
            page = UsersPage(self._api, self._runner)
        elif section.kind == navigation.KIND_DEPARTMENTS:
            page = DepartmentsPage(self._api, self._runner)
        elif section.kind == navigation.KIND_DEPARTMENT and section.department == "PURCHASE":
            page = PurchaseDashboardPage(self._api, self._runner)
        else:
            return PendingPage(section.title)
        page.session_expired.connect(self.session_expired.emit)
        return page

    def _show_page(self, row: int) -> None:
        if 0 <= row < self.stack.count():
            self.stack.setCurrentIndex(row)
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
