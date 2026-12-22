"""Content pages for the main window."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from desktop.api.models import CurrentUser

PENDING_TEXT = "Business data integration pending"
PENDING_DETAIL = "The backend does not provide business-data endpoints for this section yet. Nothing is shown here."


def plain_label(text: str = "", *, object_name: str = "", bold: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)                    # data is never interpreted as markup
    label.setWordWrap(True)
    if object_name:
        label.setObjectName(object_name)
    if bold:
        font = label.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() + 3)
        label.setFont(font)
    return label


def format_timestamp(value: str | None) -> str:
    if not value:
        return "never"
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return "unknown"


class DashboardPage(QWidget):
    def __init__(self, user: CurrentUser, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label("Dashboard", object_name="page_title", bold=True))
        layout.addWidget(plain_label(f"Welcome, {user.username}.", object_name="welcome"))
        layout.addWidget(plain_label(f"Role: {user.role_label}    Department: {user.department_label}", object_name="identity"))
        layout.addWidget(plain_label(PENDING_TEXT, object_name="pending_message", bold=True))
        layout.addWidget(plain_label(PENDING_DETAIL, object_name="pending_detail"))
        layout.addStretch(1)
