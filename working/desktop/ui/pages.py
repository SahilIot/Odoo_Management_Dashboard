"""Content pages for the main window."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QProgressBar, QPushButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.api.models import DEPARTMENTS, ROLE_LABELS, CurrentUser
from desktop.workers import TaskRunner

PENDING_TEXT = "Business data integration pending"
PENDING_DETAIL = "The backend does not provide business-data endpoints for this section yet. Nothing is shown here."


def plain_label(text: str = "", *, object_name: str = "", bold: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)                    # data is never interpreted as markup
    label.setWordWrap(True)
    if object_name:
        label.setObjectName(object_name)
    if bold:
        font = label.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() + 3)
        label.setFont(font)
    return label


def format_timestamp(value: str | None) -> str:
    if not value:
        return "never"
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return "unknown"


class PendingPage(QWidget):
    """Shown for every section that has no implemented data endpoint."""

    def __init__(self, title: str, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label(title, object_name="page_title", bold=True))
        layout.addWidget(plain_label(PENDING_TEXT, object_name="pending_message", bold=True))
        layout.addWidget(plain_label(PENDING_DETAIL, object_name="pending_detail"))
        layout.addStretch(1)


class DashboardPage(QWidget):
    def __init__(self, user: CurrentUser, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label("Dashboard", object_name="page_title", bold=True))
        layout.addWidget(plain_label(f"Welcome, {user.username}.", object_name="welcome"))
        layout.addWidget(plain_label(f"Role: {user.role_label}    Department: {user.department_label}", object_name="identity"))
        layout.addWidget(plain_label(PENDING_TEXT, object_name="pending_message", bold=True))
        layout.addWidget(plain_label(PENDING_DETAIL, object_name="pending_detail"))
        layout.addStretch(1)


class _TablePage(QWidget):
    """A read-only table loaded through the API on a worker thread."""
    session_expired = Signal()
    headers: tuple[str, ...] = ()
    title = ""

    def __init__(self, api: ApiClient, runner: TaskRunner, parent: QWidget | None = None):
        super().__init__(parent)
        self._api, self._runner = api, runner
        self._generation = 0
        self.loaded = False
        self.title_label = plain_label(self.title, object_name="page_title", bold=True)
        self.status = plain_label("", object_name="status")
        self.progress = QProgressBar()
        self.progress.setObjectName("progress")
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.hide()
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setObjectName("refresh_button")
        self.table = QTableWidget(0, len(self.headers))
        self.table.setObjectName("table")
        self.table.setHorizontalHeaderLabels(list(self.headers))
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)         # read-only: nothing can be edited
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.controls = QHBoxLayout()
        self.controls.addWidget(self.refresh_button)
        self.controls.addStretch(1)
        layout = QVBoxLayout(self)
        layout.addWidget(self.title_label)
        layout.addLayout(self.controls)
        layout.addWidget(self.progress)
        layout.addWidget(self.status)
        layout.addWidget(self.table)
        self.refresh_button.clicked.connect(self.load)

    # subclasses provide the blocking fetch and the row renderer
    def fetch(self):
        raise NotImplementedError

    def rows_for(self, data) -> list[tuple[str, ...]]:
        raise NotImplementedError

    def ensure_loaded(self) -> None:
        if not self.loaded:
            self.load()

    def _set_busy(self, busy: bool) -> None:
        self.progress.setVisible(busy)
        self.refresh_button.setEnabled(not busy)

    def load(self) -> None:
        self._generation += 1
        generation = self._generation
        self._set_busy(True)
        self.status.setText("Loading...")
        fetch = self.fetch
        self._runner.submit(fetch, lambda data: self._on_loaded(generation, data), lambda exc: self._on_failed(generation, exc))

    def _on_loaded(self, generation: int, data) -> None:
        if generation != self._generation:
            return
        self._set_busy(False)
        self.loaded = True
        self._show(data)

    def _show(self, data) -> None:
        rows = self.rows_for(data)
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                self.table.setItem(r, c, QTableWidgetItem(value))
        self.status.setText(f"{len(rows)} row(s).")

    def _on_failed(self, generation: int, exc: BaseException) -> None:
        if generation != self._generation:
            return
        self._set_busy(False)
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
            return
        self.table.setRowCount(0)
        self.status.setText(exc.message if isinstance(exc, ApiError) else "Something went wrong. Please try again.")

    def invalidate(self) -> None:
        self._generation += 1                            # ignore anything still in flight


class UsersPage(_TablePage):
    title = "Users"
    headers = ("ID", "Username", "Email", "Role", "Department", "Active", "Locked", "Last sign-in")
    PAGE_SIZE = 50

    def __init__(self, api: ApiClient, runner: TaskRunner, parent: QWidget | None = None):
        self.offset = 0
        self.has_next = False
        super().__init__(api, runner, parent)
        self.prev_button = QPushButton("Previous")
        self.prev_button.setObjectName("prev_button")
        self.next_button = QPushButton("Next")
        self.next_button.setObjectName("next_button")
        self.controls.insertWidget(1, self.prev_button)
        self.controls.insertWidget(2, self.next_button)
        self.prev_button.setEnabled(False)
        self.next_button.setEnabled(False)
        self.prev_button.clicked.connect(self._previous)
        self.next_button.clicked.connect(self._next)

    def fetch(self):
        # fetch one extra row to know whether a next page exists
        offset = self.offset
        rows = self._api.list_users(limit=self.PAGE_SIZE + 1, offset=offset)
        return rows

    def rows_for(self, data):
        self.has_next = len(data) > self.PAGE_SIZE
        return [(str(u.id), u.username, u.email or "", ROLE_LABELS.get(u.role, "Unknown"), DEPARTMENTS.get(u.department, "") if u.department else "",
                 "Yes" if u.is_active else "No", "Yes" if u.locked else "No", format_timestamp(u.last_login_at))
                for u in data[: self.PAGE_SIZE]]

    def _show(self, data) -> None:
        super()._show(data)
        self.prev_button.setEnabled(self.offset > 0)
        self.next_button.setEnabled(self.has_next)
        self.status.setText(f"Showing {self.table.rowCount()} user(s) from #{self.offset + 1}.")

    def _set_busy(self, busy: bool) -> None:
        super()._set_busy(busy)
        if busy:
            self.prev_button.setEnabled(False)
            self.next_button.setEnabled(False)

    def _next(self) -> None:
        if self.has_next:
            self.offset += self.PAGE_SIZE
            self.load()

    def _previous(self) -> None:
        if self.offset > 0:
            self.offset = max(0, self.offset - self.PAGE_SIZE)
            self.load()


class DepartmentsPage(_TablePage):
    title = "Departments"
    headers = ("Code", "Name")

    def fetch(self):
        return self._api.list_departments()

    def rows_for(self, data):
        return [(d.code, d.name) for d in data]
