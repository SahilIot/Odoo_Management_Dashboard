"""Login window: username, hidden password, progress indicator, one generic failure message."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QLineEdit, QProgressBar, QPushButton, QVBoxLayout, QWidget)

from desktop.api.client import ApiClient
from desktop.api.errors import ConnectionFailed, ServiceUnavailable
from desktop.api.models import CurrentUser
from desktop.ui.shell import BRAND_NAME, THEME_ICONS, THEME_OPTIONS, BrandMark
from desktop.ui.theme_manager import ThemeManager
from desktop.ui.widgets import Card, SegmentedControl, _IconLabel, apply_theme_tree
from desktop.workers import TaskRunner

GENERIC_FAILURE = "Sign-in failed. Check your details and try again."
MAX_USERNAME, MAX_PASSWORD = 256, 1024                      # same limits as the backend


MESSAGE_ERROR, MESSAGE_INFO = "error", "info"
KIND_ICONS = {MESSAGE_ERROR: ("warning", "overdue"), MESSAGE_INFO: ("info", "info")}


class MessageLabel(QLabel):
    """The sign-in message. Plain text; ``kind`` ('error' or 'info') drives its colour and a matching icon, so colour is never the only cue."""

    def __init__(self, icon: _IconLabel, parent: QWidget | None = None):
        super().__init__("", parent)
        self._icon = icon
        self._kind = MESSAGE_INFO
        self.setProperty("kind", self._kind)

    @property
    def kind(self) -> str:
        return self._kind

    def set_kind(self, kind: str) -> None:
        if kind not in KIND_ICONS:
            raise ValueError(f"unknown message kind {kind!r}")
        self._kind = kind
        self.setProperty("kind", kind)
        name, role = KIND_ICONS[kind]
        self._icon.set_icon(name, role)
        self.style().unpolish(self)
        self.style().polish(self)

    def setText(self, text: str) -> None:  # noqa: N802
        super().setText(text)
        self._icon.setVisible(bool(text))


class LoginWindow(QWidget):
    signed_in = Signal(object)                              # CurrentUser

    def __init__(self, api: ApiClient, runner: TaskRunner, parent: QWidget | None = None, theme: ThemeManager | None = None):
        super().__init__(parent)
        self._api, self._runner = api, runner
        self._busy = False
        self.theme = theme if theme is not None else ThemeManager()
        tokens = self.theme.tokens
        self.setObjectName("login_root")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setWindowTitle("Odoo Management Dashboard - Sign in")
        self.setMinimumSize(420, 480)
        self.resize(480, 580)

        self.brand_icon = BrandMark(tokens, 40)
        self.brand_name = QLabel(BRAND_NAME)
        self.brand_name.setObjectName("login_brand_name")
        self.brand_name.setTextFormat(Qt.PlainText)
        self.title = QLabel("Sign in")
        self.title.setObjectName("login_title")
        self.title.setTextFormat(Qt.PlainText)
        self.username = QLineEdit()
        self.username.setObjectName("username")
        self.username.setMaxLength(MAX_USERNAME)
        self.username.setPlaceholderText("Username")
        self.password = QLineEdit()
        self.password.setObjectName("password")
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setMaxLength(MAX_PASSWORD)
        self.password.setPlaceholderText("Password")
        self.button = QPushButton("Sign in")
        self.button.setObjectName("login_button")
        self.button.setDefault(True)
        self.progress = QProgressBar()
        self.progress.setObjectName("login_progress")
        self.progress.setRange(0, 0)                         # indeterminate
        self.progress.setTextVisible(False)
        self.progress.hide()
        self.message_icon = _IconLabel("info", "info", 18, tokens)
        self.message_icon.hide()
        self.message = MessageLabel(self.message_icon)
        self.message.setObjectName("login_message")
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        self.message.setAccessibleName("Sign-in message")
        self.button.setProperty("variant", "primary")
        self.button.setMinimumHeight(int(tokens["control_height"]))     # type: ignore[arg-type]
        self.username.setMinimumHeight(int(tokens["control_height"]))   # type: ignore[arg-type]
        self.password.setMinimumHeight(int(tokens["control_height"]))   # type: ignore[arg-type]
        self.username.setAccessibleName("Username")
        self.password.setAccessibleName("Password")

        def field(text: str, edit: QLineEdit) -> QLabel:
            label = QLabel(text)
            label.setObjectName("login_field_label")
            label.setTextFormat(Qt.PlainText)
            label.setBuddy(edit)
            return label

        self.card = Card(tokens)
        self.card.setObjectName("Card")
        self.card.setMaximumWidth(400)
        self.card.body.setContentsMargins(28, 28, 28, 28)
        self.card.body.setSpacing(8)
        self.card.body.addWidget(self.brand_icon, 0, Qt.AlignHCenter)
        self.card.body.addWidget(self.brand_name, 0, Qt.AlignHCenter)
        self.card.body.addSpacing(8)
        self.card.body.addWidget(self.title, 0, Qt.AlignHCenter)
        self.card.body.addSpacing(8)
        self.username_label = field("Username", self.username)
        self.password_label = field("Password", self.password)
        self.card.body.addWidget(self.username_label)
        self.card.body.addWidget(self.username)
        self.card.body.addSpacing(4)
        self.card.body.addWidget(self.password_label)
        self.card.body.addWidget(self.password)
        self.card.body.addSpacing(8)
        self.card.body.addWidget(self.button)
        self.card.body.addWidget(self.progress)
        notice = QHBoxLayout()
        notice.setSpacing(8)
        notice.addWidget(self.message_icon, 0, Qt.AlignTop)
        notice.addWidget(self.message, 1)
        self.card.body.addLayout(notice)

        self.theme_selector = SegmentedControl(THEME_OPTIONS, tokens, self.theme.name, icons=THEME_ICONS)
        self.theme_selector.setAccessibleName("Colour theme")
        selector_row = QHBoxLayout()
        selector_row.addStretch(1)
        selector_row.addWidget(self.theme_selector)
        selector_row.setContentsMargins(0, 0, 0, 0)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 16)
        layout.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.card, 100)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addStretch(1)
        layout.addLayout(selector_row)

        self.theme_selector.changed.connect(self.theme.set_theme)
        self.theme.theme_changed.connect(self._on_theme_changed)
        self.setTabOrder(self.username, self.password)
        self.setTabOrder(self.password, self.button)

        self.button.clicked.connect(self.submit)
        self.username.returnPressed.connect(self.submit)
        self.password.returnPressed.connect(self.submit)

    @property
    def busy(self) -> bool:
        return self._busy

    def _on_theme_changed(self, name: str) -> None:
        self.theme_selector.set_current(name)
        apply_theme_tree(self, self.theme.tokens)

    def show_message(self, text: str) -> None:
        self.message.set_kind(MESSAGE_INFO)
        self.message.setText(text)

    def reset(self, message: str = "") -> None:
        """Back to a clean sign-in form (used after logout or an expired session)."""
        self._set_busy(False)
        self.password.clear()
        self.message.set_kind(MESSAGE_INFO)
        self.message.setText(message)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for widget in (self.username, self.password, self.button):
            widget.setEnabled(not busy)
        self.progress.setVisible(busy)

    def submit(self) -> None:
        if self._busy:
            return
        username, password = self.username.text().strip(), self.password.text()
        self.password.clear()                               # cleared after every attempt, right away
        if not username or not password:
            self.message.set_kind(MESSAGE_ERROR)
            self.message.setText("Enter your username and password.")
            return
        self.message.setText("")
        self._set_busy(True)
        api = self._api

        def sign_in() -> CurrentUser:                       # worker thread: never touches widgets
            try:
                api.login(username, password)
                return api.get_current_user()
            except BaseException:
                api.forget_token()                          # never keep a token if sign-in did not fully succeed
                raise

        self._runner.submit(sign_in, self._on_success, self._on_error)

    def _on_success(self, user: CurrentUser) -> None:
        self._set_busy(False)
        self.password.clear()
        self.message.setText("")
        self.signed_in.emit(user)

    def _on_error(self, exc: BaseException) -> None:
        self._set_busy(False)
        self.password.clear()
        self.message.set_kind(MESSAGE_ERROR)
        if isinstance(exc, ConnectionFailed):
            self.message.setText(ConnectionFailed.default_message)
        elif isinstance(exc, ServiceUnavailable):
            self.message.setText(ServiceUnavailable.default_message)
        else:                                               # wrong credentials, locked, inactive, 422, anything else
            self.message.setText(GENERIC_FAILURE)
        self.username.setFocus()
