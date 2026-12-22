"""Shared interactive parts used by every page: counting number, skeletons, refresh button, icon tile, search field, themed dropdown and
the page cross-fade. Colours come from the theme tokens only; nothing here knows about the service or about record types.
"""
from __future__ import annotations

from typing import Mapping, Sequence

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QComboBox, QLabel, QLineEdit, QPushButton, QSizePolicy, QWidget

from desktop.ui import motion
from desktop.ui.fonts import figures
from desktop.ui.icons import draw_icon, icon_pixmap, themed_icon
from desktop.ui.widgets import Themed

Tokens = Mapping[str, object]


def mix(a: str, b: str, amount: float) -> QColor:
    """The colour ``amount`` of the way (0 to 1) from ``a`` to ``b``."""
    x, y, k = QColor(str(a)), QColor(str(b)), min(1.0, max(0.0, amount))
    return QColor(*(round(p + (q - p) * k) for p, q in ((x.red(), y.red()), (x.green(), y.green()), (x.blue(), y.blue()))))


class Pulse(QTimer):
    """A slow 0 to 1 to 0 phase for loading placeholders. It runs only between ``begin`` and ``stop``, and never when motion is off."""

    def __init__(self, widget: QWidget):
        super().__init__(widget)
        self.phase = 0.0
        self._tick = 0
        self.setInterval(50)
        self.timeout.connect(self._advance)
        self._widget = widget

    def begin(self) -> None:
        if motion.enabled():
            self.start()

    def _advance(self) -> None:
        self._tick = (self._tick + 1) % 28
        self.phase = 1 - abs(self._tick / 14 - 1)
        self._widget.update()


class CountLabel(QLabel):
    """A large figure. ``text()`` is always the real value at once; only the painted number counts up to it."""

    def __init__(self, tokens: Tokens, parent: QWidget | None = None):
        super().__init__(parent)
        self._tokens = tokens
        self._value: int | None = None
        self.loading = False
        self._pulse = Pulse(self)
        self._tween = motion.Tween(lambda _v: self.update(), int(tokens["motion_count"]), parent=self)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)

    def set_tokens(self, tokens: Tokens) -> None:
        self._tokens = tokens
        self.update()

    def set_loading(self, loading: bool) -> None:
        self.loading = loading and self._value is None
        self._pulse.begin() if self.loading else self._pulse.stop()
        self.updateGeometry()
        self.update()

    def set_value(self, value: int | None, missing: str) -> None:
        self._value = value
        self.set_loading(False)
        self.setText(missing if value is None else f"{value:,}")
        if value is None:
            self._tween.jump(0)
        elif self.isVisible():
            self._tween.to(value)
        else:
            self._tween.jump(value)

    def sizeHint(self) -> QSize:  # noqa: N802
        metrics = QFontMetricsF(figures(self.font()))
        width = 44 if self.loading else int(metrics.horizontalAdvance(self.text())) + 3
        return QSize(width, int(metrics.capHeight() * 1.45))

    minimumSizeHint = sizeHint

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self.loading:
            p.setPen(Qt.NoPen)
            p.setBrush(mix(self._tokens["skeleton"], self._tokens["surface_alt"], self._pulse.phase * 0.7))
            p.drawRoundedRect(QRectF(0, 3, 44, self.height() - 6), 6, 6)
        else:
            text = self.text() if self._value is None or not self._tween.running else f"{round(self._tween.value):,}"
            font = figures(self.font())
            p.setFont(font)
            p.setPen(self.palette().color(self.foregroundRole()))
            p.drawText(QPointF(0, (self.height() + QFontMetricsF(font).capHeight()) / 2), text)
        p.end()


class IconTile(QLabel):
    """An icon on a softly tinted rounded square. ``emphasis`` (0 to 1) enlarges the icon a little while its card is hovered."""

    def __init__(self, icon: str, role: str, tokens: Tokens, size: int = 38, icon_size: int = 21, parent: QWidget | None = None):
        super().__init__(parent)
        self._icon, self._role, self._icon_size = icon, role, icon_size
        self._emphasis = 0.0
        self.setFixedSize(size, size)
        self.setTextFormat(Qt.PlainText)
        self.set_tokens(tokens)

    def set_tokens(self, tokens: Tokens) -> None:
        self._tokens = tokens
        self.setPixmap(icon_pixmap(self._icon, str(tokens[self._role]), self._icon_size))
        self.update()

    def set_emphasis(self, amount: float) -> None:
        self._emphasis = amount
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(str(self._tokens[f"{self._role}_soft"])))
        radius = int(self._tokens["radius_lg"]) - 2
        p.drawRoundedRect(QRectF(self.rect()), radius, radius)
        side = self._icon_size * (1 + 0.14 * self._emphasis)
        box = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
        draw_icon(p, self._icon, box, str(self._tokens[self._role]))
        p.end()


class RefreshButton(QPushButton, Themed):
    """'Refresh' with an icon that turns while data is loading and shows a short check mark when it has arrived."""

    def __init__(self, tokens: Tokens, accessible_name: str, parent: QWidget | None = None):
        super().__init__("Refresh", parent)
        self._init_theme(tokens)
        self.setObjectName("refresh_button")
        self.setAccessibleName(accessible_name)
        self.setCursor(Qt.PointingHandCursor)
        self.setIconSize(QSize(16, 16))
        self.busy = False
        self._angle = 0
        self._spin = QTimer(self)
        self._spin.setInterval(33)
        self._spin.timeout.connect(self._turn)
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(1400)
        self._settle.timeout.connect(self._restyle)
        self._restyle()

    def begin(self) -> None:
        self.busy = True
        self._settle.stop()
        self._angle = 0
        self._restyle()
        if motion.enabled():
            self._spin.start()

    def finish(self, ok: bool = True) -> None:
        was_busy, self.busy = self.busy, False
        self._spin.stop()
        self._restyle()
        if ok and was_busy:
            self.setIcon(themed_icon("check", self.tokens, "normal", 16))
            self._settle.start()

    def _turn(self) -> None:
        self._angle = (self._angle + 15) % 360
        pm = QPixmap(32, 32)
        pm.setDevicePixelRatio(2)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.translate(8, 8)
        p.rotate(self._angle)
        draw_icon(p, "refresh", QRectF(-8, -8, 16, 16), str(self.tokens["accent"]))
        p.end()
        icon = QIcon(pm)
        icon.addPixmap(pm, QIcon.Disabled)                 # keeps its colour while the button is disabled during the request
        self.setIcon(icon)

    def _restyle(self) -> None:
        self.setIcon(themed_icon("refresh", self.tokens, "accent" if self.busy else "text_secondary", 16))


class SearchField(QLineEdit, Themed):
    """A search box with a magnifier and a clear button. ``searched`` is emitted a moment after typing stops."""

    searched = Signal(str)

    def __init__(self, tokens: Tokens, placeholder: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("search_field")
        self.setPlaceholderText(placeholder)
        self.setAccessibleName(placeholder)
        self.setMaxLength(100)
        self._magnifier = self.addAction(QIcon(), QLineEdit.LeadingPosition)
        self._clear = self.addAction(QIcon(), QLineEdit.TrailingPosition)
        self._clear.setToolTip("Clear search")
        self._clear.triggered.connect(self.clear)
        self._clear.setVisible(False)
        self._delay = QTimer(self)
        self._delay.setSingleShot(True)
        self._delay.setInterval(250)
        self._delay.timeout.connect(lambda: self.searched.emit(self.text().strip()))
        self.textChanged.connect(self._typed)
        self._restyle()

    def _typed(self, text: str) -> None:
        self._clear.setVisible(bool(text))
        self._delay.start()

    def _restyle(self) -> None:
        self._magnifier.setIcon(themed_icon("search", self.tokens, "text_muted", 16))
        self._clear.setIcon(themed_icon("close", self.tokens, "text_secondary", 14))


class Dropdown(QComboBox, Themed):
    """A dropdown of (key, label) options with a painted chevron. It ignores the mouse wheel until it has been clicked."""

    def __init__(self, tokens: Tokens, name: str, options: Sequence[tuple[str, str]], parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(name)
        self.setToolTip(name)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.setMinimumWidth(92)                         # may be narrower than its longest option in a small window
        for key, label in options:
            self.addItem(label, key)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()                               # scrolling the page over it must not change a filter

    @property
    def key(self) -> str:
        return str(self.currentData())

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        p = QPainter(self)
        draw_icon(p, "chevron_down", QRectF(self.width() - 22, self.height() / 2 - 7, 14, 14), str(self.tokens["text_secondary"]), 2.0)
        p.end()

    def _restyle(self) -> None:
        self.update()


class SkeletonTable(QWidget, Themed):
    """Grey placeholder rows in the shape of a table, shown only while the first page of a list is loading."""

    ROWS = 7

    def __init__(self, tokens: Tokens, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self._pulse = Pulse(self)
        self.setAccessibleName("Loading records")
        self.setMinimumHeight(260)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def start(self) -> None:
        self._pulse.begin()
        self.show()

    def stop(self) -> None:
        self._pulse.stop()
        self.hide()

    def paintEvent(self, _event) -> None:  # noqa: N802
        t = self.tokens
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        head, row = int(t["table_header_height"]), int(t["row_height"])
        columns, gap = (0.15, 0.24, 0.1, 0.13, 0.15, 0.12), 24
        width = self.width() - 32 - gap * (len(columns) - 1)
        for r in range(-1, self.ROWS):
            top = 0 if r < 0 else head + r * row
            height = head if r < 0 else row
            if top + height > self.height():
                break
            p.setPen(Qt.NoPen)
            p.setBrush(mix(t["skeleton"], t["surface"], (0.35 if r >= 0 else 0.0) + self._pulse.phase * 0.35))
            x = 16.0
            for i, share in enumerate(columns):
                w = width * share / sum(columns)
                p.drawRoundedRect(QRectF(x, top + height / 2 - 5, w * (0.55 + 0.4 * ((r * 7 + i * 5) % 6) / 5), 10), 5, 5)
                x += w + gap
            p.setPen(QColor(str(t["divider"])))
            p.drawLine(QPointF(0, top + height - 0.5), QPointF(self.width(), top + height - 0.5))
        p.end()

    def _restyle(self) -> None:
        self.update()


class CrossFade(QWidget):
    """A picture of the page being left, laid over the new page and faded out. It never takes clicks and removes itself."""

    def __init__(self, target: QWidget):
        super().__init__(target)
        self._picture = target.grab()
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setGeometry(target.rect())
        self._tween = motion.Tween(lambda _v: self.update(), 170, value=1.0, parent=self, on_done=self.deleteLater)

    @classmethod
    def over(cls, target: QWidget) -> "CrossFade | None":
        """Call before switching pages, then ``begin()`` on the result afterwards. None when motion is off or nothing is on screen."""
        return cls(target) if motion.enabled() and target.isVisible() else None

    def begin(self) -> None:
        self.show()
        self.raise_()
        self._tween.to(0.0)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setOpacity(max(0.0, self._tween.value))
        p.drawPixmap(0, 0, self._picture)
        p.end()
