"""Application controller: owns the API client, shows the login window or the main window."""
from __future__ import annotations

from PySide6.QtCore import QObject

from desktop.api.client import ApiClient
from desktop.api.errors import ApiError
from desktop.api.models import CurrentUser
from desktop.ui.login_window import LoginWindow
from desktop.ui.main_window import MainWindow
from desktop.ui.theme_manager import ThemeManager
from desktop.workers import TaskRunner

LOGOUT_NOTICE = "You have been signed out."
LOGOUT_OFFLINE_NOTICE = "Signed out on this computer. The backend could not be reached to revoke the session; it expires on its own within 15 minutes."
EXPIRED_NOTICE = "Your session has ended. Please sign in again."


class AppController(QObject):
    def __init__(self, api: ApiClient, runner: TaskRunner | None = None, parent: QObject | None = None,
                 theme: ThemeManager | None = None):
        super().__init__(parent)
        self.api = api
        self.runner = runner or TaskRunner(self)
        self.theme = theme if theme is not None else ThemeManager(parent=self)   # session-only; survives logout and sign-in
        self.login_window = LoginWindow(api, self.runner, theme=self.theme)
        self.main_window: MainWindow | None = None
        self.login_window.signed_in.connect(self._on_signed_in)

    def start(self) -> None:
        self.login_window.reset()
        self.login_window.show()

    # ---- transitions ------------------------------------------------------------------------------------------------
    def _on_signed_in(self, user: CurrentUser) -> None:
        old = self.main_window
        window = MainWindow(user, self.api, self.runner, theme=self.theme)
        window.logout_requested.connect(self._on_logout_requested)
        window.session_expired.connect(self._on_session_expired)
        self.main_window = window
        window.show()                                  # show the new window BEFORE hiding the old one (no moment
        self.login_window.hide()                       # without a visible window, so the app cannot quit)
        self._discard(old)

    def _discard(self, window: MainWindow | None) -> None:
        if window is not None:
            window.invalidate_pages()
            window.hide()
            window.deleteLater()

    def _drop_main_window(self) -> None:
        window, self.main_window = self.main_window, None
        self._discard(window)

    def _on_logout_requested(self) -> None:
        window = self.main_window
        if window is None:
            return
        window.set_logout_enabled(False)
        api = self.api

        def revoke() -> bool:
            try:
                api.logout()
                return True
            except ApiError:
                return False                          # logout() already forgot the token locally

        self._runner_submit_logout(revoke)

    def _runner_submit_logout(self, revoke) -> None:
        self.runner.submit(revoke, lambda ok: self._back_to_login(LOGOUT_NOTICE if ok else LOGOUT_OFFLINE_NOTICE),
                           lambda exc: self._back_to_login(LOGOUT_OFFLINE_NOTICE))

    def _on_session_expired(self) -> None:
        self.api.forget_token()
        self._back_to_login(EXPIRED_NOTICE)

    def _back_to_login(self, notice: str) -> None:
        self.api.forget_token()
        self.login_window.reset(notice)
        self.login_window.show()                       # login first, then remove the main window
        self.login_window.username.setFocus()
        self._drop_main_window()

    # ---- shutdown ---------------------------------------------------------------------------------------------------
    def shutdown(self) -> None:
        """Best effort: revoke the session (short timeout), forget the token, stop background work."""
        try:
            if self.api.is_authenticated:
                self.api.logout(timeout=2.0)
        except ApiError:
            pass
        finally:
            self.api.forget_token()
            self.runner.shutdown()
            self._drop_main_window()
