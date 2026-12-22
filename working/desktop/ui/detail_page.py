"""A full-page detail view: a title, the cached-data note, the environment chip and ONE section (a table with paging and Open in Odoo links).

Used by the dashboard cards. Vertically scrolling, never sideways; content is centred up to ``CONTENT_MAX_WIDTH``.
"""
from __future__ import annotations

from typing import Mapping

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from desktop.ui.responsive import CONTENT_MAX_WIDTH, PAGE_PADDING
from desktop.ui.widgets import StatusChip, Themed

Tokens = Mapping[str, object]

ENVIRONMENT_LABEL = "Environment label: TEST (configured, not independently verified)."
CACHED_NOTE = "Cached from the last synchronisation, not a live Odoo query."


class DetailPage(QScrollArea, Themed):
    session_expired = Signal()

    def __init__(self, tokens: Tokens, title: str, section: QWidget, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("detail_page")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setAccessibleName(title)
        self.section = section
        canvas = QWidget()
        canvas.setObjectName("detail_canvas")
        outer = QHBoxLayout(canvas)
        outer.setContentsMargins(PAGE_PADDING, 8, PAGE_PADDING, 24)
        outer.setSpacing(0)
        self.content = QWidget()
        self.content.setObjectName("detail_content")
        self.content.setMaximumWidth(CONTENT_MAX_WIDTH)
        outer.addStretch(1)
        outer.addWidget(self.content, 100)
        outer.addStretch(1)
        col = QVBoxLayout(self.content)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)
        header = QHBoxLayout()
        header.setSpacing(12)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("page_title")
        self.title_label.setTextFormat(Qt.PlainText)
        self.environment_chip = StatusChip(ENVIRONMENT_LABEL, "info", tokens)
        self.environment_chip.setObjectName("environment_chip")
        header.addWidget(self.title_label, 0, Qt.AlignVCenter)
        header.addStretch(1)
        header.addWidget(self.environment_chip, 0, Qt.AlignVCenter)
        col.addLayout(header)
        self.note_label = QLabel(CACHED_NOTE)
        self.note_label.setObjectName("cached_note")
        self.note_label.setTextFormat(Qt.PlainText)
        self.note_label.setWordWrap(True)
        col.addWidget(self.note_label)
        if hasattr(section, "heading"):
            section.heading.hide()                     # the page title above already names the list
        if hasattr(section, "session_expired"):
            section.session_expired.connect(self.session_expired)
        col.addWidget(section)
        col.addStretch(1)
        self.setWidget(canvas)
        self._restyle()

    @property
    def loaded(self) -> bool:
        return bool(getattr(self.section, "loaded", False))

    def ensure_loaded(self) -> None:
        if hasattr(self.section, "ensure_loaded"):
            self.section.ensure_loaded()

    def reload(self) -> None:
        if hasattr(self.section, "reload"):
            self.section.reload()

    def invalidate(self) -> None:
        if hasattr(self.section, "invalidate"):
            self.section.invalidate()

    def _restyle(self) -> None:
        t = self.tokens
        self.setStyleSheet(f"QScrollArea#detail_page {{ background: {t['bg']}; border: none; }} "
                           f"QWidget#detail_canvas, QWidget#detail_content {{ background: {t['bg']}; }}")
        self.note_label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;")
