"""Reusable themed building blocks (Stage 7B.1a): card, panel, KPI card, status chip, segmented control, banners, empty and
loading states, section headings, fact grid and read-only inspector parts.

Rules every component follows:
* colours, sizes and fonts come only from the injected token mapping (``theme.get_tokens``); a widget never names a colour;
* ``apply_theme(tokens)`` restyles a component (and its children) without rebuilding it;
* meaning is never carried by colour alone: states always add an icon and a text name, and each component sets an accessible name;
* every label is plain text, so values coming from data can never be interpreted as markup;
* no purchase-specific or API-model knowledge lives here: components take plain strings and numbers.
"""
from __future__ import annotations

from typing import Iterable, Mapping, Sequence

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeyEvent, QPainter
from PySide6.QtWidgets import (QButtonGroup, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout,
                               QWidget)

from desktop.ui.icons import icon_pixmap, themed_icon
from desktop.ui.theme import STATES, state_colors

Tokens = Mapping[str, object]
EMPTY_VALUE = "—"  # shown for a missing value; never a made-up number
STATE_NAMES = {"normal": "Normal", "warning": "Warning", "overdue": "Overdue", "info": "Information", "neutral": "Neutral"}
STATE_ICONS = {"normal": "success", "warning": "warning", "overdue": "warning", "info": "info", "neutral": "chevron_right"}
BANNER_KINDS = {"error": "overdue", "partial": "warning", "stale": "warning", "info": "info", "success": "normal"}
BANNER_NAMES = {"error": "Error", "partial": "Partial data", "stale": "Out of date", "info": "Information", "success": "Success"}


def _px(tokens: Tokens, key: str) -> int:
    return int(tokens[key])  # type: ignore[arg-type]


def _text(value: object) -> str:
    return EMPTY_VALUE if value is None or str(value).strip() == "" else str(value)


def _label(text: str = "", wrap: bool = False) -> QLabel:
    lab = QLabel(text)
    lab.setTextFormat(Qt.PlainText)
    lab.setWordWrap(wrap)
    return lab


class _IconLabel(QLabel):
    """A label that shows one themed icon."""

    def __init__(self, name: str, role: str, size: int, tokens: Tokens):
        super().__init__()
        self._name, self._role, self._size = name, role, size
        self.setTextFormat(Qt.PlainText)
        self.setFixedSize(size, size)
        self.setAccessibleName("")
        self.set_theme(tokens)

    def set_icon(self, name: str, role: str | None = None) -> None:
        self._name = name
        self._role = role or self._role
        self._draw()

    def set_theme(self, tokens: Tokens) -> None:
        self._tokens = tokens
        self._draw()

    def _draw(self) -> None:
        self.setPixmap(icon_pixmap(self._name, str(self._tokens[self._role]), self._size))


class Themed:
    """Mixin: remembers the tokens and restyles on ``apply_theme``."""

    tokens: Tokens

    def _init_theme(self, tokens: Tokens) -> None:
        self.tokens = tokens

    def apply_theme(self, tokens: Tokens) -> None:
        self.tokens = tokens
        self._restyle()
        for child in self.findChildren(QWidget):  # type: ignore[attr-defined]
            if isinstance(child, _IconLabel):
                child.set_theme(tokens)
            elif isinstance(child, Themed):
                child.tokens = tokens
                child._restyle()

    def _restyle(self) -> None:  # pragma: no cover - overridden
        raise NotImplementedError


def apply_theme_tree(root: QWidget, tokens: Tokens) -> None:
    """Apply a theme to ``root`` and every themed component beneath it."""
    if isinstance(root, Themed):
        root.apply_theme(tokens)
    for child in root.findChildren(QWidget):
        if isinstance(child, _IconLabel):
            child.set_theme(tokens)
        elif isinstance(child, Themed):
            child.tokens = tokens
            child._restyle()


def _label_css(tokens: Tokens, color: str, size: str, weight: str = "weight_regular") -> str:
    return f"color: {tokens[color]}; font-size: {tokens[size]}pt; font-weight: {tokens[weight]}; background: transparent; border: none;"


# ---- Card / Panel / heading -------------------------------------------------------------------------------------------------------
class Card(QFrame, Themed):
    """A surface with a subtle border. ``body`` is the layout to add content to."""

    def __init__(self, tokens: Tokens, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("Card")
        self.setFrameShape(QFrame.NoFrame)
        self.body = QVBoxLayout(self)
        pad = _px(tokens, "card_padding")
        self.body.setContentsMargins(pad, pad, pad, pad)
        self.body.setSpacing(_px(tokens, "space_2"))
        self._restyle()

    def _restyle(self) -> None:
        t = self.tokens
        self.setStyleSheet(f"QFrame#Card {{ background: {t['surface']}; border: {t['border_width']}px solid {t['border']}; "
                           f"border-radius: {t['radius_lg']}px; }}")


class SectionHeading(QWidget, Themed):
    """A title with an optional one-line subtitle and an optional icon."""

    def __init__(self, title: str, tokens: Tokens, subtitle: str | None = None, icon: str | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(_px(tokens, "space_2"))
        self._icon = _IconLabel(icon, "text_secondary", _px(tokens, "icon_md"), tokens) if icon else None
        if self._icon:
            row.addWidget(self._icon, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.title_label = _label(title)
        self.subtitle_label = _label(subtitle or "", wrap=True)
        self.subtitle_label.setVisible(bool(subtitle))
        col.addWidget(self.title_label)
        col.addWidget(self.subtitle_label)
        row.addLayout(col, 1)
        self.setAccessibleName(title)
        self._restyle()

    def _restyle(self) -> None:
        t = self.tokens
        self.title_label.setStyleSheet(_label_css(t, "text", "font_subtitle", "weight_semibold"))
        self.subtitle_label.setStyleSheet(_label_css(t, "text_muted", "font_caption"))


class Panel(Card):
    """A card with a section heading; add content to ``body``."""

    def __init__(self, title: str, tokens: Tokens, subtitle: str | None = None, icon: str | None = None, parent: QWidget | None = None):
        super().__init__(tokens, parent)
        self.heading = SectionHeading(title, tokens, subtitle, icon)
        self.body.addWidget(self.heading)
        self.setAccessibleName(title)


# ---- Status chip --------------------------------------------------------------------------------------------------------------------
class StatusChip(QFrame, Themed):
    """A small pill: tinted background, an icon and the text. The state's name is part of the accessible name."""

    def __init__(self, text: str, state: str, tokens: Tokens, icon: str | None = None, parent: QWidget | None = None):
        if state not in STATES:
            raise ValueError(f"unknown state {state!r}; expected one of {STATES}")
        super().__init__(parent)
        self._init_theme(tokens)
        self._state = state
        self.setObjectName("Chip")
        row = QHBoxLayout(self)
        row.setContentsMargins(_px(tokens, "space_2"), _px(tokens, "space_1") // 2, _px(tokens, "space_2"), _px(tokens, "space_1") // 2)
        row.setSpacing(_px(tokens, "space_1"))
        self._icon = _IconLabel(icon or STATE_ICONS[state], state, _px(tokens, "icon_sm") - 2, tokens)
        self.text_label = _label(text)
        row.addWidget(self._icon)
        row.addWidget(self.text_label)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self._restyle()
        self._name()

    def _name(self) -> None:
        self.setAccessibleName(f"{STATE_NAMES[self._state]}: {self.text_label.text()}")

    @property
    def state(self) -> str:
        return self._state

    def set_state(self, state: str, text: str | None = None) -> None:
        if state not in STATES:
            raise ValueError(f"unknown state {state!r}; expected one of {STATES}")
        self._state = state
        if text is not None:
            self.text_label.setText(text)
        self._icon.set_icon(STATE_ICONS[state], state)
        self._restyle()
        self._name()

    def _restyle(self) -> None:
        fg, soft, border = state_colors(self.tokens, self._state)
        t = self.tokens
        self.setStyleSheet(f"QFrame#Chip {{ background: {soft}; border: {t['border_width']}px solid {border}; "
                           f"border-radius: {t['radius_pill']}px; }}")
        self.text_label.setStyleSheet(f"color: {fg}; font-size: {t['font_caption']}pt; font-weight: {t['weight_semibold']}; "
                                      "background: transparent; border: none;")
        self._icon.set_icon(STATE_ICONS[self._state], self._state)


# ---- Segmented control --------------------------------------------------------------------------------------------------------------
class SegmentedControl(QFrame, Themed):
    """A row of mutually exclusive options (for example Light / Dark). Left/Right arrows move the selection."""

    changed = Signal(str)

    def __init__(self, options: Sequence[tuple[str, str]], tokens: Tokens, current: str | None = None, parent: QWidget | None = None,
                 icons: Mapping[str, str] | None = None):
        if not options or len({k for k, _ in options}) != len(options):
            raise ValueError("options must be a non-empty list of unique (key, label) pairs")
        super().__init__(parent)
        self._init_theme(tokens)
        self._icons = dict(icons or {})
        self.setObjectName("Segmented")
        self._keys = [k for k, _ in options]
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        row = QHBoxLayout(self)
        row.setContentsMargins(2, 2, 2, 2)
        row.setSpacing(2)
        self._buttons: dict[str, QPushButton] = {}
        for key, text in options:
            b = QPushButton(text)
            b.setCheckable(True)
            b.setFlat(True)
            b.setFocusPolicy(Qt.StrongFocus)
            b.setMinimumHeight(_px(tokens, "control_height_sm"))
            b.setAccessibleName(text)
            b.setCursor(Qt.PointingHandCursor)
            b.installEventFilter(self)  # arrow keys on a focused button
            b.toggled.connect(self._draw_icons)
            self._group.addButton(b)
            self._buttons[key] = b
            row.addWidget(b)
            b.clicked.connect(lambda _=False, k=key: self._on_click(k))
        self._current = current if current in self._keys else self._keys[0]
        self._buttons[self._current].setChecked(True)
        self.setAccessibleName("Options: " + ", ".join(t for _, t in options))
        self._restyle()

    @property
    def current(self) -> str:
        return self._current

    @property
    def keys(self) -> list[str]:
        return list(self._keys)

    def set_current(self, key: str) -> None:
        if key not in self._buttons:
            raise ValueError(f"unknown option {key!r}")
        if key != self._current:
            self._current = key
            self._buttons[key].setChecked(True)
            self.changed.emit(key)
        else:
            self._buttons[key].setChecked(True)

    def _draw_icons(self, _checked: bool = False) -> None:
        for key, name in self._icons.items():
            if key in self._buttons:
                self._buttons[key].setIcon(themed_icon(name, self.tokens, "accent" if self._buttons[key].isChecked() else "text_muted", 16))

    def _on_click(self, key: str) -> None:
        if key != self._current:
            self._current = key
            self.changed.emit(key)
        self._buttons[key].setChecked(True)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        self._arrow(event)

    def eventFilter(self, obj, event):  # noqa: N802
        if event.type() == QEvent.KeyPress and obj in self._buttons.values() and event.key() in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down):
            self._arrow(event)
            return event.isAccepted()
        return super().eventFilter(obj, event)

    def _arrow(self, event: QKeyEvent) -> None:
        step = {Qt.Key_Right: 1, Qt.Key_Down: 1, Qt.Key_Left: -1, Qt.Key_Up: -1}.get(event.key())
        if step is None or not self.isEnabled():
            event.ignore()
            return
        i = max(0, min(len(self._keys) - 1, self._keys.index(self._current) + step))
        self.set_current(self._keys[i])
        self._buttons[self._keys[i]].setFocus()
        event.accept()

    def _restyle(self) -> None:
        t = self.tokens
        self._draw_icons()
        self.setStyleSheet(
            f"QFrame#Segmented {{ background: {t['surface_alt']}; border: {t['border_width']}px solid {t['border_control']}; "
            f"border-radius: {t['radius_md']}px; }}"
            f"QFrame#Segmented QPushButton {{ background: transparent; color: {t['text_secondary']}; border: {t['border_width']}px solid transparent; "
            f"border-radius: {t['radius_sm']}px; padding: 0 {t['space_3']}px; font-size: {t['font_body']}pt; font-weight: {t['weight_medium']}; }}"
            f"QFrame#Segmented QPushButton:hover {{ background: {t['button_secondary_hover']}; }}"
            f"QFrame#Segmented QPushButton:checked {{ background: {t['accent_soft']}; color: {t['accent']}; "
            f"font-weight: {t['weight_semibold']}; }}"
            f"QFrame#Segmented QPushButton:focus {{ border: {t['focus_width']}px solid {t['focus']}; }}"
            f"QFrame#Segmented QPushButton:disabled {{ color: {t['disabled_fg']}; background: transparent; }}")


# ---- Banner / empty / loading --------------------------------------------------------------------------------------------------------
class StateBanner(QFrame, Themed):
    """A full-width message: error, partial data, out of date, information or success; with an optional action button."""

    action_clicked = Signal()

    def __init__(self, kind: str, text: str, tokens: Tokens, action_text: str | None = None, parent: QWidget | None = None):
        if kind not in BANNER_KINDS:
            raise ValueError(f"unknown banner kind {kind!r}; expected one of {tuple(BANNER_KINDS)}")
        super().__init__(parent)
        self._init_theme(tokens)
        self._kind = kind
        self.setObjectName("Banner")
        row = QHBoxLayout(self)
        row.setContentsMargins(_px(tokens, "space_3"), _px(tokens, "space_2"), _px(tokens, "space_3"), _px(tokens, "space_2"))
        row.setSpacing(_px(tokens, "space_3"))
        self._icon = _IconLabel(STATE_ICONS[BANNER_KINDS[kind]], BANNER_KINDS[kind], _px(tokens, "icon_md"), tokens)
        self.kind_label = _label(BANNER_NAMES[kind])
        self.text_label = _label(text, wrap=True)
        row.addWidget(self._icon, 0, Qt.AlignTop)
        row.addWidget(self.kind_label, 0, Qt.AlignTop)
        row.addWidget(self.text_label, 1)
        self.action_button = QPushButton(action_text or "")
        self.action_button.setVisible(bool(action_text))
        self.action_button.clicked.connect(self.action_clicked)
        row.addWidget(self.action_button, 0, Qt.AlignVCenter)
        self.setAccessibleName(f"{BANNER_NAMES[kind]}: {text}")
        self._restyle()

    @property
    def kind(self) -> str:
        return self._kind

    def _restyle(self) -> None:
        fg, soft, border = state_colors(self.tokens, BANNER_KINDS[self._kind])
        t = self.tokens
        self.setStyleSheet(f"QFrame#Banner {{ background: {soft}; border: {t['border_width']}px solid {border}; border-radius: {t['radius_md']}px; }}")
        self.kind_label.setStyleSheet(f"color: {fg}; font-size: {t['font_body']}pt; font-weight: {t['weight_semibold']}; background: transparent; border: none;")
        self.text_label.setStyleSheet(_label_css(t, "text", "font_body"))
        self.action_button.setStyleSheet(
            f"QPushButton {{ background: {t['button_secondary_bg']}; color: {t['button_secondary_fg']}; border: {t['border_width']}px solid {t['border_strong']}; "
            f"border-radius: {t['radius_sm']}px; padding: 0 {t['space_3']}px; min-height: {t['control_height_sm']}px; }}"
            f"QPushButton:hover {{ background: {t['button_secondary_hover']}; }}"
            f"QPushButton:focus {{ border: {t['focus_width']}px solid {t['focus']}; }}")
        self._icon.set_icon(STATE_ICONS[BANNER_KINDS[self._kind]], BANNER_KINDS[self._kind])


class EmptyState(QFrame, Themed):
    """Centred "nothing here" message with an icon, a title and an explanation."""

    def __init__(self, title: str, text: str, tokens: Tokens, icon: str = "info", parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("Empty")
        col = QVBoxLayout(self)
        col.setContentsMargins(*(_px(tokens, "space_6"),) * 4)
        col.setSpacing(_px(tokens, "space_2"))
        col.setAlignment(Qt.AlignCenter)
        self._icon = _IconLabel(icon, "text_muted", _px(tokens, "icon_lg") + 8, tokens)
        self.title_label = _label(title)
        self.text_label = _label(text, wrap=True)
        for w in (self.title_label, self.text_label):
            w.setAlignment(Qt.AlignCenter)
        col.addWidget(self._icon, 0, Qt.AlignCenter)
        col.addWidget(self.title_label)
        col.addWidget(self.text_label)
        self.setAccessibleName(f"{title}. {text}")
        self._restyle()

    def _restyle(self) -> None:
        t = self.tokens
        self.setStyleSheet("QFrame#Empty { background: transparent; border: none; }")
        self.title_label.setStyleSheet(_label_css(t, "text", "font_subtitle", "weight_semibold"))
        self.text_label.setStyleSheet(_label_css(t, "text_muted", "font_body"))


class _Bar(QWidget):
    """Thin indeterminate bar, painted from tokens."""

    def __init__(self, tokens: Tokens):
        super().__init__()
        self.tokens, self.phase = tokens, 0.0
        self.setFixedHeight(4)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(str(self.tokens["track"])))
        p.drawRoundedRect(QRectF(self.rect()), 2, 2)
        w = self.width()
        seg = w * 0.3
        x = (w + seg) * self.phase - seg
        p.setBrush(QColor(str(self.tokens["accent"])))
        p.setClipRect(self.rect())
        p.drawRoundedRect(QRectF(x, 0, seg, self.height()), 2, 2)
        p.end()


class LoadingState(QFrame, Themed):
    """"Loading ..." with a thin moving bar. The timer runs only between ``start()`` and ``stop()``."""

    def __init__(self, text: str, tokens: Tokens, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("Loading")
        col = QVBoxLayout(self)
        col.setContentsMargins(*(_px(tokens, "space_6"),) * 4)
        col.setSpacing(_px(tokens, "space_3"))
        col.setAlignment(Qt.AlignCenter)
        self.text_label = _label(text)
        self.text_label.setAlignment(Qt.AlignCenter)
        self.bar = _Bar(tokens)
        self.bar.setMaximumWidth(240)
        col.addWidget(self.text_label)
        col.addWidget(self.bar, 0, Qt.AlignCenter)
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._tick)
        self.setAccessibleName(text)
        self._restyle()

    @property
    def is_running(self) -> bool:
        return self._timer.isActive()

    def start(self) -> None:
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def _tick(self) -> None:
        self.bar.phase = (self.bar.phase + 0.03) % 1.0
        self.bar.update()

    def _restyle(self) -> None:
        self.bar.tokens = self.tokens
        self.setStyleSheet("QFrame#Loading { background: transparent; border: none; }")
        self.text_label.setStyleSheet(_label_css(self.tokens, "text_muted", "font_body"))
        self.bar.update()


# ---- KPI card -------------------------------------------------------------------------------------------------------------------------
class KpiCard(QFrame, Themed):
    """Title, main value, supporting text; optionally an icon, a semantic state and a small visual (for example a MiniBar).

    A state is shown as an icon and its name next to the title as well as by colour. With ``interactive=True`` the card takes
    keyboard focus, shows hover / selected / focus states and emits ``clicked`` on click, Enter or Space.
    """

    clicked = Signal()

    def __init__(self, title: str, value: object, tokens: Tokens, supporting: str | None = None, icon: str | None = None,
                 state: str | None = None, visual: QWidget | None = None, interactive: bool = False, parent: QWidget | None = None):
        if state is not None and state not in STATES:
            raise ValueError(f"unknown state {state!r}; expected one of {STATES}")
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("Kpi")
        self._state, self._interactive, self._selected, self._hover = state, bool(interactive), False, False
        self.setMinimumHeight(_px(tokens, "kpi_min_height"))
        self.setAttribute(Qt.WA_Hover, True)
        outer = QVBoxLayout(self)
        pad = _px(tokens, "card_padding")
        outer.setContentsMargins(pad, pad - 4, pad, pad - 4)
        outer.setSpacing(_px(tokens, "space_1"))
        top = QHBoxLayout()
        top.setSpacing(_px(tokens, "space_2"))
        self._icon = _IconLabel(icon, "text_secondary", _px(tokens, "icon_md") - 2, tokens) if icon else None
        if self._icon:
            top.addWidget(self._icon)
        self.title_label = _label(title)
        top.addWidget(self.title_label, 1)
        self._state_icon = _IconLabel(STATE_ICONS[state or "neutral"], state or "neutral", _px(tokens, "icon_sm") - 2, tokens)
        self.state_label = _label(STATE_NAMES[state] if state else "")
        self._state_icon.setVisible(bool(state))
        self.state_label.setVisible(bool(state))
        top.addWidget(self._state_icon)
        top.addWidget(self.state_label)
        outer.addLayout(top)
        self.value_label = _label(_text(value))
        self.supporting_label = _label(supporting or "", wrap=True)
        self.supporting_label.setVisible(bool(supporting))
        outer.addWidget(self.value_label)
        outer.addWidget(self.supporting_label)
        self.visual = visual
        if visual is not None:
            outer.addWidget(visual)
        outer.addStretch(1)
        if self._interactive:
            self.setFocusPolicy(Qt.StrongFocus)
            self.setCursor(Qt.PointingHandCursor)
        self._restyle()
        self._name()

    # -- state ---------------------------------------------------------------------------------------------------------------------
    @property
    def state(self) -> str | None:
        return self._state

    @property
    def interactive(self) -> bool:
        return self._interactive

    @property
    def selected(self) -> bool:
        return self._selected

    def set_value(self, value: object, supporting: str | None = None, state: str | None = None) -> None:
        self.value_label.setText(_text(value))
        if supporting is not None:
            self.supporting_label.setText(supporting)
            self.supporting_label.setVisible(bool(supporting))
        if state is not None:
            if state not in STATES:
                raise ValueError(f"unknown state {state!r}; expected one of {STATES}")
            self._state = state
            self._state_icon.set_icon(STATE_ICONS[state], state)
            self.state_label.setText(STATE_NAMES[state])
            self._state_icon.setVisible(True)
            self.state_label.setVisible(True)
        self._restyle()
        self._name()

    def set_selected(self, selected: bool) -> None:
        self._selected = bool(selected)
        self._restyle()
        self._name()

    def _name(self) -> None:
        parts = [f"{self.title_label.text()}: {self.value_label.text()}"]
        if self.supporting_label.text():
            parts.append(self.supporting_label.text())
        if self._state:
            parts.append(STATE_NAMES[self._state])
        if self._interactive and self._selected:
            parts.append("selected")
        self.setAccessibleName(". ".join(parts))

    # -- interaction ---------------------------------------------------------------------------------------------------------------
    def event(self, e) -> bool:  # noqa: N802
        if self._interactive and e.type() in (QEvent.HoverEnter, QEvent.HoverLeave):
            self._hover = e.type() == QEvent.HoverEnter
            self._restyle()
        elif e.type() in (QEvent.FocusIn, QEvent.FocusOut, QEvent.EnabledChange):
            self._restyle()
        return super().event(e)

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        if self._interactive and self.isEnabled() and e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        if self._interactive and self.isEnabled() and e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.clicked.emit()
            e.accept()
        else:
            super().keyPressEvent(e)

    def _restyle(self) -> None:
        t = self.tokens
        disabled = self._interactive and not self.isEnabled()
        bg, border, width = str(t["surface"]), str(t["border"]), int(t["border_width"])
        if disabled:
            bg = str(t["disabled_bg"])
        elif self._selected:
            bg, border, width = str(t["accent_soft"]), str(t["accent"]), int(t["focus_width"])
        elif self._interactive and self._hover:
            bg, border = str(t["surface_alt"]), str(t["border_strong"])
        if self._interactive and self.hasFocus():
            border, width = str(t["focus"]), int(t["focus_width"])
        self.setStyleSheet(f"QFrame#Kpi {{ background: {bg}; border: {width}px solid {border}; border-radius: {t['radius_lg']}px; }}")
        muted = "disabled_fg" if disabled else "text_muted"
        self.title_label.setStyleSheet(_label_css(t, muted, "font_caption", "weight_semibold"))
        self.value_label.setStyleSheet(_label_css(t, "disabled_fg" if disabled else "text", "font_kpi", "weight_semibold"))
        self.supporting_label.setStyleSheet(_label_css(t, "disabled_fg" if disabled else "text_secondary", "font_caption"))
        if self._state:
            fg = state_colors(t, self._state)[0]
            self.state_label.setStyleSheet(f"color: {fg}; font-size: {t['font_caption']}pt; font-weight: {t['weight_semibold']}; "
                                           "background: transparent; border: none;")


# ---- Fact grid and inspector ---------------------------------------------------------------------------------------------------------
class FactGrid(QWidget, Themed):
    """Label / value pairs in two columns. Missing values show a dash, never a guess."""

    def __init__(self, tokens: Tokens, facts: Iterable[tuple[str, object]] = (), parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(_px(tokens, "space_4"))
        self._grid.setVerticalSpacing(_px(tokens, "space_1"))
        self._grid.setColumnStretch(1, 1)
        self._facts: list[tuple[str, str]] = []
        self._labels: list[tuple[QLabel, QLabel]] = []
        self.set_facts(facts)

    def facts(self) -> list[tuple[str, str]]:
        return list(self._facts)

    def set_facts(self, facts: Iterable[tuple[str, object]]) -> None:
        for k, v in self._labels:
            self._grid.removeWidget(k); self._grid.removeWidget(v)
            k.deleteLater(); v.deleteLater()
        self._labels, self._facts = [], []
        for row, (label, value) in enumerate(facts):
            k, v = _label(str(label)), _label(_text(value), wrap=True)
            v.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self._grid.addWidget(k, row, 0, Qt.AlignTop)
            self._grid.addWidget(v, row, 1, Qt.AlignTop)
            self._labels.append((k, v))
            self._facts.append((str(label), _text(value)))
        self.setAccessibleName("; ".join(f"{k}: {v}" for k, v in self._facts))
        self._restyle()

    def _restyle(self) -> None:
        for k, v in self._labels:
            k.setStyleSheet(_label_css(self.tokens, "text_muted", "font_caption"))
            v.setStyleSheet(_label_css(self.tokens, "text", "font_body", "weight_medium"))


class InspectorSection(QWidget, Themed):
    """A small heading above a fact grid."""

    def __init__(self, title: str, tokens: Tokens, facts: Iterable[tuple[str, object]] = (), parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(_px(tokens, "space_1"))
        self.title_label = _label(title.upper())
        self.grid = FactGrid(tokens, facts)
        col.addWidget(self.title_label)
        col.addWidget(self.grid)
        self.setAccessibleName(title)
        self._restyle()

    def _restyle(self) -> None:
        self.title_label.setStyleSheet(_label_css(self.tokens, "text_muted", "font_caption", "weight_semibold"))


class InspectorHeader(QWidget, Themed):
    """Title, a subtitle and a status chip for the record being inspected."""

    def __init__(self, title: str, tokens: Tokens, subtitle: str | None = None, chip_text: str | None = None,
                 state: str = "neutral", parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(_px(tokens, "space_1"))
        self.title_label = _label(title, wrap=True)
        self.subtitle_label = _label(subtitle or "", wrap=True)
        self.subtitle_label.setVisible(bool(subtitle))
        self.chip = StatusChip(chip_text or "", state, tokens)
        self.chip.setVisible(bool(chip_text))
        for w in (self.title_label, self.subtitle_label):
            col.addWidget(w)
        col.addWidget(self.chip, 0, Qt.AlignLeft)
        self.setAccessibleName(title)
        self._restyle()

    def _restyle(self) -> None:
        self.title_label.setStyleSheet(_label_css(self.tokens, "text", "font_subtitle", "weight_semibold"))
        self.subtitle_label.setStyleSheet(_label_css(self.tokens, "text_muted", "font_caption"))


class Inspector(Card):
    """A read-only detail panel: header, sections of facts, or an empty state. It never edits or opens anything."""

    def __init__(self, tokens: Tokens, empty_title: str = "Nothing selected", empty_text: str = "Select a row to see its details.",
                 parent: QWidget | None = None):
        super().__init__(tokens, parent)
        self._empty = EmptyState(empty_title, empty_text, tokens, icon="search")
        self.body.addWidget(self._empty)
        self._content = QWidget()
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(_px(tokens, "space_4"))
        self.body.addWidget(self._content)
        self._content.setVisible(False)
        self.header: InspectorHeader | None = None
        self.sections: list[InspectorSection] = []
        self.setAccessibleName(empty_title)

    @property
    def is_empty(self) -> bool:
        return not self._content.isVisible()

    def clear(self) -> None:
        for w in ([self.header] if self.header else []) + self.sections:
            self._content_layout.removeWidget(w)
            w.deleteLater()
        self.header, self.sections = None, []
        self._content.setVisible(False)
        self._empty.setVisible(True)

    def set_content(self, title: str, sections: Sequence[tuple[str, Iterable[tuple[str, object]]]], subtitle: str | None = None,
                    chip_text: str | None = None, state: str = "neutral") -> None:
        self.clear()
        self.header = InspectorHeader(title, self.tokens, subtitle, chip_text, state)
        self._content_layout.addWidget(self.header)
        for name, facts in sections:
            s = InspectorSection(name, self.tokens, facts)
            self.sections.append(s)
            self._content_layout.addWidget(s)
        self._empty.setVisible(False)
        self._content.setVisible(True)
        self.setAccessibleName(title)
