"""Login window: username, hidden password, progress indicator, one generic failure message."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QFormLayout, QLabel, QLineEdit, QProgressBar, QPushButton, QVBoxLayout, QWidget)

from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, ConnectionFailed, LoginFailed, ServiceUnavailable
from desktop.api.models import CurrentUser
from desktop.workers import TaskRunner

GENERIC_FAILURE = "Sign-in failed. Check your details and try again."
MAX_USERNAME, MAX_PASSWORD = 256, 1024                      # same limits as the backend


class LoginWindow(QWidget):
    signed_in = Signal(object)                              # CurrentUser

    def __init__(self, api: ApiClient, runner: TaskRunner, parent: QWidget | None = None):
        super().__init__(parent)
        self._api, self._runner = api, runner
        self._busy = False
        self.setWindowTitle("Odoo Management Dashboard - Sign in")
        self.setMinimumWidth(360)

        self.title = QLabel("Sign in")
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
        self.message = QLabel("")
        self.message.setObjectName("login_message")
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        self.message.setAccessibleName("Sign-in message")

        form = QFormLayout()
        form.addRow("Username", self.username)
        form.addRow("Password", self.password)
        layout = QVBoxLayout(self)
        layout.addWidget(self.title)
        layout.addLayout(form)
        layout.addWidget(self.button)
        layout.addWidget(self.progress)
        layout.addWidget(self.message)

        self.button.clicked.connect(self.submit)
        self.username.returnPressed.connect(self.submit)
        self.password.returnPressed.connect(self.submit)

    @property
    def busy(self) -> bool:
        return self._busy

    def show_message(self, text: str) -> None:
        self.message.setText(text)

    def reset(self, message: str = "") -> None:
        """Back to a clean sign-in form (used after logout or an expired session)."""
        self._set_busy(False)
        self.password.clear()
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
        if isinstance(exc, ConnectionFailed):
            self.message.setText(ConnectionFailed.default_message)
        elif isinstance(exc, ServiceUnavailable):
            self.message.setText(ServiceUnavailable.default_message)
        else:                                               # wrong credentials, locked, inactive, 422, anything else
            self.message.setText(GENERIC_FAILURE)
        self.username.setFocus()
