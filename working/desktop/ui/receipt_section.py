"""Receipt tracking section of Purchase Analytics (Stage 7C): an honest statement that receipt data is not available yet.

The approved purchase data holds ten purchase-order fields and nothing about receipts. Receipt progress, received and remaining
quantities and "fully received" cannot be known from the order state, so none of them is shown or estimated. This section says exactly
which read-only data would be needed. It makes no request and shows no figure.
"""
from __future__ import annotations

from typing import Mapping

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from desktop.ui.widgets import EmptyState, Panel, StateBanner, Themed

Tokens = Mapping[str, object]

TITLE = "Receipt tracking"
HEADLINE = "Receipt data is not available"
EXPLANATION = ("The approved purchase data contains no receipt information, so this page cannot show whether a receipt has started, how much "
               "has been received, or whether an order is fully received. An order is never treated as received, partly received or "
               "unreceived because of its state or its dates.")
NEEDED = (
    ("Purchase order", "receipt status, effective (actual receipt) date, created date"),
    ("Purchase order line", "ordered quantity, received quantity, and the order it belongs to"),
    ("Stock transfer (receipt)", "state, scheduled date, and the order it comes from"),
)
APPROVAL_NOTE = ("Showing receipts needs the owner to approve these fields and models for read-only collection first. Until then the "
                 "Scheduled deliveries, Scheduled date passed and Older than 3 days sections show what the order dates alone can support.")


class ReceiptSection(QWidget, Themed):
    """No requests, no data: a clear statement of what is missing."""

    def __init__(self, tokens: Tokens, api=None, runner=None, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("receipt_section")
        self.setAccessibleName(TITLE)
        self.loaded = True
        self.requests_started = 0
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(16)
        panel = Panel(TITLE, tokens, "Receipts in progress, received and remaining quantities, receipt progress")
        panel.body.addWidget(EmptyState(HEADLINE, EXPLANATION, tokens, icon="info"))
        self.needed_labels = []
        heading = QLabel("What would be needed (read-only):")
        heading.setTextFormat(Qt.PlainText)
        panel.body.addWidget(heading)
        for name, fields in NEEDED:
            label = QLabel(f"{name}: {fields}")
            label.setTextFormat(Qt.PlainText)
            label.setWordWrap(True)
            panel.body.addWidget(label)
            self.needed_labels.append(label)
        col.addWidget(panel)
        self.note = StateBanner("info", APPROVAL_NOTE, tokens)
        col.addWidget(self.note)
        self.panel = panel

    def ensure_loaded(self) -> None:
        return None

    def invalidate(self) -> None:
        return None

    def _restyle(self) -> None:
        return None
