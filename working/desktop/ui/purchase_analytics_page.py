"""Purchase Analytics page (Stage 7B.1c).

Header, a four-section switcher and the sections. Only "Purchase attention" is implemented in this stage (``attention_section``); the
other three are clearly marked placeholders for later stages. Without an API client and task runner (as in the frame tests) the
attention section stays empty and says it is not connected. The working Stage 7A page remains available through
``PURCHASE_PAGE_VARIANT`` in ``main_window.py``.
"""
from __future__ import annotations

from typing import Mapping

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from desktop.api.client import ApiClient
from desktop.ui.attention_section import AttentionSection
from desktop.ui.responsive import CONTENT_MAX_WIDTH, PAGE_PADDING
from desktop.ui.widgets import EmptyState, Panel, SegmentedControl, StatusChip, Themed
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]

PAGE_TITLE = "Purchase Analytics"
ENVIRONMENT_LABEL = "Environment label: TEST (configured, not independently verified)."
CACHED_NOTE = "Cached from the last synchronisation, not a live Odoo query."
PLACEHOLDER_NAME = "Placeholder"
PLACEHOLDER_TEXT = "Nothing is loaded here yet. This section is reserved for a later stage."

SECTIONS = (("attention", "Purchase attention"), ("suppliers", "Supplier analysis"), ("follow_up", "Follow-up"),
            ("orders", "All purchase orders"))


def placeholder_section(title: str, tokens: Tokens) -> Panel:
    panel = Panel(title, tokens, None)
    panel.setMinimumHeight(210)
    panel.body.addWidget(EmptyState(PLACEHOLDER_NAME, PLACEHOLDER_TEXT, tokens, icon="info"))
    return panel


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

        header = QVBoxLayout()
        header.setSpacing(6)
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
        header.addWidget(self.title_label)
        header.addWidget(self.subtitle_label)
        header.addWidget(self.environment_chip, 0, Qt.AlignLeft)
        col.addLayout(header)

        self.switcher = SegmentedControl(SECTIONS, tokens, "attention")
        self.switcher.setObjectName("section_switcher")
        col.addWidget(self.switcher, 0, Qt.AlignLeft)

        self.attention = AttentionSection(tokens, api, runner)
        self.attention.session_expired.connect(self.session_expired)
        self.sections: dict[str, QWidget] = {"attention": self.attention}
        for key, title in SECTIONS[1:]:
            self.sections[key] = placeholder_section(title, tokens)
        for key, widget in self.sections.items():
            col.addWidget(widget)
            widget.setVisible(key == "attention")
        col.addStretch(1)
        self.switcher.changed.connect(self.show_section)

        # the attention section's parts, under the names the frame tests and the main window already use
        self.kpi_grid, self.panel_grid = self.attention.kpi_grid, self.attention.panel_grid
        self.cards, self.panels = self.attention.cards, self.attention.panels

        self.setWidget(canvas)
        self._restyle()

    # -- sections ----------------------------------------------------------------------------------------------------------------------
    @property
    def current_section(self) -> str:
        return self.switcher.current

    def show_section(self, key: str) -> None:
        if key not in self.sections:
            return
        for name, widget in self.sections.items():
            widget.setVisible(name == key)
        if self.switcher.current != key:
            self.switcher.set_current(key)
        if key == "attention":
            self.attention.ensure_loaded()

    # -- page interface used by the main window ------------------------------------------------------------------------------------
    @property
    def loaded(self) -> bool:
        return self.attention.loaded

    def ensure_loaded(self) -> None:
        if self.switcher.current == "attention":
            self.attention.ensure_loaded()

    def invalidate(self) -> None:
        self.attention.invalidate()

    # -- theme -------------------------------------------------------------------------------------------------------------------------
    def _restyle(self) -> None:
        t = self.tokens
        self.setStyleSheet(f"QScrollArea#purchase_analytics_page {{ background: {t['bg']}; border: none; }} "
                           f"QWidget#pa_canvas, QWidget#pa_content {{ background: {t['bg']}; }}")
        self.subtitle_label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;")
