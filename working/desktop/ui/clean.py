"""Small building blocks for the cleaned-up Purchase Analytics screen: a compact section list, a collapsed "About this view" note, a
collapsible "More filters" area, a plain filter card and dropdowns that ignore the mouse wheel until they are clicked.

Nothing here talks to the service. Colours come from the theme tokens only.
"""
from __future__ import annotations

from typing import Iterable, Mapping, Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QDateEdit, QFrame, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from desktop.ui.widgets import Themed

Tokens = Mapping[str, object]


class NoWheelCombo(QComboBox):
    """A dropdown that changes only when it has been clicked into: scrolling the page over it must not alter a filter."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


class NoWheelDateEdit(QDateEdit):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


class SectionNav(QFrame, Themed):
    """A compact vertical list of the page's sections. Same interface as the segmented control it replaces."""

    changed = Signal(str)

    def __init__(self, options: Sequence[tuple[str, str]], tokens: Tokens, current: str | None = None, parent: QWidget | None = None):
        if not options or len({k for k, _ in options}) != len(options):
            raise ValueError("options must be a non-empty list of unique (key, label) pairs")
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("SectionNav")
        self._keys = [k for k, _ in options]
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        self._buttons: dict[str, QPushButton] = {}
        for key, text in options:
            b = QPushButton(text)
            b.setCheckable(True)
            b.setFlat(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.StrongFocus)
            b.setAccessibleName(text)
            b.setObjectName("nav_" + key)
            b.setMinimumHeight(int(tokens["control_height"]))
            self._group.addButton(b)
            self._buttons[key] = b
            col.addWidget(b)
            b.clicked.connect(lambda _=False, k=key: self._on_click(k))
        col.addStretch(1)
        self._current = current if current in self._keys else self._keys[0]
        self._buttons[self._current].setChecked(True)
        self.setAccessibleName("Purchase sections")
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        self.setFixedWidth(176)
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

    def _on_click(self, key: str) -> None:
        if key != self._current:
            self._current = key
            self.changed.emit(key)
        self._buttons[key].setChecked(True)

    def _restyle(self) -> None:
        t = self.tokens
        self.setStyleSheet(
            "QFrame#SectionNav { background: transparent; border: none; } "
            f"QFrame#SectionNav QPushButton {{ background: transparent; color: {t['text_secondary']}; border: none; text-align: left; "
            f"padding: 6px 12px; border-radius: {t['radius_md']}px; font-size: {t['font_body']}pt; }} "
            f"QFrame#SectionNav QPushButton:hover {{ background: {t['button_secondary_hover']}; color: {t['text']}; }} "
            f"QFrame#SectionNav QPushButton:checked {{ background: {t['accent_soft']}; color: {t['accent']}; "
            f"font-weight: {t['weight_semibold']}; }} "
            f"QFrame#SectionNav QPushButton:focus {{ border: {t['focus_width']}px solid {t['focus']}; }}")


class LinkButton(QPushButton):
    """A flat, text-only button in the accent colour (for 'About this view' and 'More filters')."""

    def __init__(self, text: str, tokens: Tokens, parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setFlat(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.set_tokens(tokens)

    def set_tokens(self, tokens: Tokens) -> None:
        t = tokens
        self.setStyleSheet(f"QPushButton {{ background: transparent; color: {t['accent']}; border: none; padding: 2px 4px; "
                           f"font-size: {t['font_body']}pt; text-align: left; }} QPushButton:hover {{ text-decoration: underline; }} "
                           f"QPushButton:focus {{ border: {t['focus_width']}px solid {t['focus']}; }}")


class Collapsible(QWidget, Themed):
    """A link-style toggle that shows or hides its ``body`` layout. Collapsed by default."""

    toggled = Signal(bool)

    def __init__(self, closed_text: str, open_text: str, tokens: Tokens, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self._closed_text, self._open_text = closed_text, open_text
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)
        self.toggle = LinkButton(closed_text, tokens)
        self.toggle.setCheckable(True)
        self.toggle.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.toggle.toggled.connect(self._toggled)
        col.addWidget(self.toggle, 0, Qt.AlignLeft)
        self.panel = QWidget()
        self.body = QVBoxLayout(self.panel)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(6)
        self.panel.hide()
        col.addWidget(self.panel)

    @property
    def expanded(self) -> bool:
        return self.toggle.isChecked()

    def set_expanded(self, on: bool) -> None:
        self.toggle.setChecked(on)

    def _toggled(self, on: bool) -> None:
        self.panel.setVisible(on)
        self.toggle.setText(self._open_text if on else self._closed_text)
        self.toggled.emit(on)

    def _restyle(self) -> None:
        self.toggle.set_tokens(self.tokens)


class AboutThisView(Collapsible):
    """The section's explanatory notes, kept one click away instead of always on screen."""

    def __init__(self, tokens: Tokens, notes: Iterable[QWidget] = (), parent: QWidget | None = None):
        super().__init__("About this view", "Hide notes", tokens, parent)
        self.setObjectName("about_this_view")
        for note in notes:
            self.body.addWidget(note)

    def add(self, widget: QWidget) -> None:
        self.body.addWidget(widget)


class FilterCard(QFrame, Themed):
    """A quiet container for the filters (no heading). Add rows to ``body``."""

    def __init__(self, tokens: Tokens, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("FilterCard")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(16, 12, 16, 12)
        self.body.setSpacing(10)
        self._restyle()

    def _restyle(self) -> None:
        t = self.tokens
        self.setStyleSheet(f"QFrame#FilterCard {{ background: {t['surface']}; border: {t['border_width']}px solid {t['border']}; "
                           f"border-radius: {t['radius_lg']}px; }} QFrame#FilterCard QLabel {{ background: transparent; border: none; "
                           f"color: {t['text_muted']}; font-size: {t['font_caption']}pt; }}")


def style_table(table, tokens: Tokens) -> None:
    """One table look for every list: no grid, generous rows, subtle separators, a quiet header."""
    t = tokens
    table.setShowGrid(False)
    table.setAlternatingRowColors(False)
    table.verticalHeader().setDefaultSectionSize(int(t["row_height"]))
    table.horizontalHeader().setMinimumHeight(int(t["table_header_height"]))
    table.setStyleSheet(
        f"QTableWidget {{ background: {t['surface']}; border: none; gridline-color: {t['divider']}; outline: none; }} "
        f"QTableWidget::item {{ padding: 4px 8px; border-bottom: {t['border_width']}px solid {t['divider']}; }} "
        f"QTableWidget::item:selected {{ background: {t['selection_bg']}; color: {t['selection_fg']}; }} "
        f"QHeaderView::section {{ background: {t['surface']}; color: {t['text_muted']}; border: none; "
        f"border-bottom: {t['border_width']}px solid {t['border']}; padding: 6px 8px; font-size: {t['font_caption']}pt; "
        f"font-weight: {t['weight_semibold']}; }}")


def caption_label(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    return label
