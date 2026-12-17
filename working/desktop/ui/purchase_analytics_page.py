"""Purchase Analytics page (Stage 7B.2).

Header, a four-section switcher and the sections. "Purchase attention" (``attention_section``) and "Supplier analysis"
(``supplier_section``) are implemented; the other two are clearly marked placeholders for later stages. Without an API client and task
runner (as in the frame tests) the sections stay empty and say they are not connected. Each section loads the first time it is shown. The working Stage 7A page remains available through
``PURCHASE_PAGE_VARIANT`` in ``main_window.py``.
"""
from __future__ import annotations

from typing import Mapping

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from desktop.api.client import ApiClient
from desktop.ui.attention_section import AttentionSection
from desktop.ui.responsive import CONTENT_MAX_WIDTH, PAGE_PADDING
from desktop.ui.follow_up_section import FollowUpSection
from desktop.ui.orders_section import OrdersSection
from desktop.ui.nem_delays_section import NemDelaysSection
from desktop.ui.supplier_section import SupplierSection
from desktop.ui.clean import SectionNav
from desktop.ui.widgets import EmptyState, Panel, StatusChip, Themed
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]

PAGE_TITLE = "Purchase Analytics"
ENVIRONMENT_LABEL = "Environment label: TEST (configured, not independently verified)."
CACHED_NOTE = "Cached from the last synchronisation, not a live Odoo query."
PLACEHOLDER_NAME = "Placeholder"
PLACEHOLDER_TEXT = "Nothing is loaded here yet. This section is reserved for a later stage."

SECTIONS = (("attention", "Purchase attention"), ("receipts", "PO Receipt NEM delays"), ("scheduled", "Scheduled deliveries"),
            ("passed", "Date passed"), ("older", "Older than 3 days"), ("suppliers", "Supplier analysis"), ("follow_up", "Follow-up"),
            ("orders", "All purchase orders"))
SCHEDULED_NOTE = "Confirmed open orders whose scheduled date is today or later. Nothing here says the goods have arrived or will arrive."
PASSED_NOTE = ("Confirmed open orders whose scheduled date has passed. Receipt data is not available, so these are not called late or "
               "unreceived: the goods may already have been received.")
OLDER_NOTE = "Orders whose order date is more than 3 days ago. Age is counted from the order date and is separate from any delivery date."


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

        # the sections: a compact list on the left, the chosen section on the right
        self.switcher = SectionNav(SECTIONS, tokens, "attention")
        self.switcher.setObjectName("section_switcher")
        body = QHBoxLayout()
        body.setSpacing(24)
        body.addWidget(self.switcher, 0, Qt.AlignTop)
        self.section_column = QVBoxLayout()
        self.section_column.setSpacing(16)
        body.addLayout(self.section_column, 1)
        col.addLayout(body)

        self.attention = AttentionSection(tokens, api, runner)
        self.attention.session_expired.connect(self.session_expired)
        self.suppliers = SupplierSection(tokens, api, runner)
        self.suppliers.session_expired.connect(self.session_expired)
        self.follow_up = FollowUpSection(tokens, api, runner)
        self.follow_up.session_expired.connect(self.session_expired)
        self.orders = OrdersSection(tokens, api, runner)
        self.orders.session_expired.connect(self.session_expired)
        self.receipts = NemDelaysSection(tokens, api, runner)
        self.receipts.session_expired.connect(self.session_expired)
        self.scheduled = OrdersSection(tokens, api, runner, preset={"group": "open", "schedule": "on_time", "sort": "expected_date",
                                                                     "direction": "asc"},
                                       title="Scheduled deliveries", accessible="Scheduled deliveries", intro=SCHEDULED_NOTE)
        self.passed = OrdersSection(tokens, api, runner, preset={"group": "open", "schedule": "passed", "sort": "expected_date",
                                                                  "direction": "asc"},
                                    title="Scheduled date passed", accessible="Scheduled date passed", intro=PASSED_NOTE)
        self.older = OrdersSection(tokens, api, runner, preset={"group": "open", "age": "over_3", "sort": "order_date", "direction": "asc"},
                                   title="Orders older than 3 days", accessible="Orders older than 3 days", intro=OLDER_NOTE)
        for section in (self.scheduled, self.passed, self.older):
            section.session_expired.connect(self.session_expired)
        self.sections: dict[str, QWidget] = {"attention": self.attention, "receipts": self.receipts, "scheduled": self.scheduled,
                                             "passed": self.passed, "older": self.older, "suppliers": self.suppliers,
                                             "follow_up": self.follow_up, "orders": self.orders}
        for key, widget in self.sections.items():
            self.section_column.addWidget(widget)
            widget.setVisible(key == "attention")
        self.section_column.addStretch(1)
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
        self.sections[key].ensure_loaded()

    # -- page interface used by the main window ------------------------------------------------------------------------------------
    @property
    def loaded(self) -> bool:
        return self.attention.loaded

    def ensure_loaded(self) -> None:
        self.sections[self.switcher.current].ensure_loaded()

    def invalidate(self) -> None:
        for widget in self.sections.values():
            widget.invalidate()

    # -- theme -------------------------------------------------------------------------------------------------------------------------
    def _restyle(self) -> None:
        t = self.tokens
        self.setStyleSheet(f"QScrollArea#purchase_analytics_page {{ background: {t['bg']}; border: none; }} "
                           f"QWidget#pa_canvas, QWidget#pa_content {{ background: {t['bg']}; }}")
        self.subtitle_label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;")
