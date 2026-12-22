"""The session theme (Stage 7B.1b): which of the Light / Dark token sets is active, and applying it to the running application.

Session-only by design: the choice lives in this object for as long as the application runs and is never written anywhere (no settings
store, no file, no environment). A new application session therefore always starts in Light. Switching emits ``theme_changed`` only when
the theme really changes and never touches the API or reloads pages.
"""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QStyleFactory

from desktop.ui.fonts import load_fonts
from desktop.ui.shell import shell_stylesheet
from desktop.ui.theme import THEME_LIGHT, THEME_NAMES, build_palette, build_stylesheet, get_tokens

STYLE_NAME = "Fusion"


class ThemeManager(QObject):
    theme_changed = Signal(str)

    def __init__(self, initial: str = THEME_LIGHT, parent: QObject | None = None):
        super().__init__(parent)
        get_tokens(initial)                      # refuses unknown names
        self._name = initial
        self._app: QApplication | None = None

    @property
    def name(self) -> str:
        return self._name

    @property
    def tokens(self):
        return get_tokens(self._name)

    @property
    def installed(self) -> bool:
        return self._app is not None

    def stylesheet(self) -> str:
        """The application stylesheet for the current theme: the generic 7B.1a rules plus the shell rules."""
        return build_stylesheet(self.tokens) + shell_stylesheet(self.tokens)

    def install(self, app: QApplication) -> None:
        """Use the Fusion style and apply the current theme's palette and stylesheet to ``app``."""
        style = QStyleFactory.create(STYLE_NAME)
        if style is not None:
            app.setStyle(style)
        load_fonts()
        self._app = app
        self._apply()

    def set_theme(self, name: str) -> bool:
        """Switch theme. Returns True if it changed. Unknown names raise ``ValueError`` and change nothing."""
        if name not in THEME_NAMES:
            raise ValueError(f"unknown theme {name!r}; expected one of {THEME_NAMES}")
        if name == self._name:
            return False
        self._name = name
        self._apply()
        self.theme_changed.emit(name)
        return True

    def _apply(self) -> None:
        app = self._app
        if app is None:
            return
        windows = [w for w in app.topLevelWidgets() if w.isVisible()]
        for w in windows:
            w.setUpdatesEnabled(False)
        try:
            app.setPalette(build_palette(self.tokens))
            app.setStyleSheet(self.stylesheet())
        finally:
            for w in windows:
                w.setUpdatesEnabled(True)
