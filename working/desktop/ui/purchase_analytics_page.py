"""Purchase Analytics page: the header and the one remaining section, "PO Receipt NEM — Delayed Orders" (``nem_delays_section``).

Without an API client and task runner (as in the frame tests) the section stays empty and says it is not connected. The section loads the
first time the page is shown.
"""
from __future__ import annotations

from typing import Mapping

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from desktop.api.client import ApiClient
from desktop.ui.nem_delays_section import NemDelaysSection
from desktop.ui.responsive import CONTENT_MAX_WIDTH, PAGE_PADDING
from desktop.ui.widgets import StatusChip, Themed
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]

PAGE_TITLE = "Purchase Analytics"
ENVIRONMENT_LABEL = "Environment label: TEST (configured, not independently verified)."
CACHED_NOTE = "Cached from the last synchronisation, not a live Odoo query."


class PurchaseAnalyticsPage(QScrollArea, Themed):
    """Vertically scrolling page. It never scrolls horizontally and keeps its content centred up to ``CONTENT_MAX_WIDTH``."""

    session_expired = Signal()

    def __init__(self, tokens: Tokens, api: ApiClient | None = None, runner: TaskRunner | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("purchase_analytics_page")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setAccessibleName(PAGE_TITLE)

        canvas = QWidget()
        canvas.setObjectName("pa_canvas")
        outer = QHBoxLayout(canvas)
        outer.setContentsMargins(PAGE_PADDING, 16, PAGE_PADDING, 24)
        outer.setSpacing(0)
        self.content = QWidget()
        self.content.setObjectName("pa_content")
        self.content.setMaximumWidth(CONTENT_MAX_WIDTH)
        outer.addStretch(1)
        outer.addWidget(self.content, 100)
        outer.addStretch(1)

        col = QVBoxLayout(self.content)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(16)

        header = QHBoxLayout()
        header.setSpacing(12)
        self.title_label = QLabel(PAGE_TITLE)
        self.title_label.setObjectName("page_title")
        self.title_label.setTextFormat(Qt.PlainText)
        self.subtitle_label = QLabel(CACHED_NOTE)
        self.subtitle_label.setObjectName("cached_note")
        self.subtitle_label.setTextFormat(Qt.PlainText)
        self.subtitle_label.setWordWrap(True)
        self.environment_chip = StatusChip(ENVIRONMENT_LABEL, "info", tokens)
        self.environment_chip.setObjectName("environment_chip")
        self.environment_label = self.environment_chip.text_label
        header.addWidget(self.title_label, 0, Qt.AlignVCenter)
        header.addStretch(1)
        header.addWidget(self.environment_chip, 0, Qt.AlignVCenter)
        col.addLayout(header)
        col.addWidget(self.subtitle_label)

        self.receipts = NemDelaysSection(tokens, api, runner)
        self.receipts.session_expired.connect(self.session_expired)
        col.addWidget(self.receipts)
        col.addStretch(1)

        self.setWidget(canvas)
        self._restyle()

    # -- page interface used by the main window ------------------------------------------------------------------------------------
    @property
    def loaded(self) -> bool:
        return self.receipts.loaded

    def ensure_loaded(self) -> None:
        self.receipts.ensure_loaded()

    def invalidate(self) -> None:
        self.receipts.invalidate()

    # -- theme -------------------------------------------------------------------------------------------------------------------------
    def _restyle(self) -> None:
        t = self.tokens
        self.setStyleSheet(f"QScrollArea#purchase_analytics_page {{ background: {t['bg']}; border: none; }} "
                           f"QWidget#pa_canvas, QWidget#pa_content {{ background: {t['bg']}; }}")
        self.subtitle_label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;")
