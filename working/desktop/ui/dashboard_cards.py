"""The dashboard home: exactly two large cards, each showing a live count from the backend, and the full-page detail view behind each card.

* PO Receipt NEM — Delayed Orders  -> the table of Ready NEM purchase receipts with a Delay Count of 5 or more
* Incoming QC NEM — Ready Receipts -> the table of Ready Incoming QC NEM receipts with the dashboard-observed time in Ready

Each card's number comes from the SAME endpoint (and therefore the same backend filter) as its table, so the count and the rows always agree.
Read-only. A card shows a dash, never a made-up number, when its count cannot be loaded.
"""
from __future__ import annotations

from typing import Mapping

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QStackedWidget,
                               QVBoxLayout, QWidget)

from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.ui import icons
from desktop.ui.detail_page import DetailPage
from desktop.ui.incoming_qc_section import IncomingQcSection
from desktop.ui.nem_delays_section import NemDelaysSection
from desktop.ui.responsive import CONTENT_MAX_WIDTH, PAGE_PADDING
from desktop.ui.widgets import Themed
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]

HOME_TITLE = "Odoo Dashboard"
NEM_TITLE = "PO Receipt NEM — Delayed Orders"
QC_TITLE = "Incoming QC NEM — Ready Receipts"
NEM_CAPTION = "Ready NEM receipts with a Delay Count of 5 or more"
QC_CAPTION_UNKNOWN = "Ready Incoming QC NEM receipts"
VIEW_DETAILS = "View Details →"
BACK_TEXT = "← Back to Dashboard"
UNAVAILABLE = "—"
NARROW_WIDTH = 760                      # below this the two cards stack instead of sitting side by side


class DashboardCard(QPushButton, Themed):
    """One large clickable card: icon, title, big live count, caption and 'View Details →'. Hover and keyboard focus are visible."""

    def __init__(self, tokens: Tokens, key: str, title: str, icon: str, state: str, caption: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.key, self._icon, self._state = key, icon, state
        self.setObjectName(f"card_{key}")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(190)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setAccessibleName(title)
        col = QVBoxLayout(self)
        col.setContentsMargins(24, 20, 24, 20)
        col.setSpacing(8)
        top = QHBoxLayout()
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(36, 36)
        self.title_label = QLabel(title)
        self.title_label.setWordWrap(True)
        top.addWidget(self.icon_label, 0, Qt.AlignTop)
        top.addSpacing(8)
        top.addWidget(self.title_label, 1, Qt.AlignVCenter)
        col.addLayout(top)
        col.addStretch(1)
        self.total_caption = QLabel("Total")
        self.count_label = QLabel(UNAVAILABLE)
        self.caption_label = QLabel(caption)
        self.caption_label.setWordWrap(True)
        self.action_label = QLabel(VIEW_DETAILS)
        for label in (self.icon_label, self.title_label, self.total_caption, self.count_label, self.caption_label, self.action_label):
            label.setTextFormat(Qt.PlainText)
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
        col.addWidget(self.total_caption)
        col.addWidget(self.count_label)
        col.addWidget(self.caption_label)
        col.addSpacing(4)
        col.addWidget(self.action_label)
        self.count: int | None = None
        self._restyle()

    def set_count(self, count: int | None, caption: str | None = None) -> None:
        self.count = count
        self.count_label.setText(UNAVAILABLE if count is None else f"{count:,}")
        if caption is not None:
            self.caption_label.setText(caption)
        self.setAccessibleDescription("" if count is None else f"{count} records")

    def _restyle(self) -> None:
        t = self.tokens
        state, soft, border = self._state, f"{self._state}_soft", f"{self._state}_border"
        self.setStyleSheet(
            f"QPushButton#{self.objectName()} {{ background: {t['surface']}; border: {t['border_width']}px solid {t['border']}; "
            f"border-radius: {t['radius_lg']}px; text-align: left; }} "
            f"QPushButton#{self.objectName()}:hover {{ border-color: {t[border]}; background: {t['surface_alt']}; }} "
            f"QPushButton#{self.objectName()}:focus {{ border: {t['focus_width']}px solid {t['focus']}; }}")
        self.icon_label.setPixmap(icons.icon_pixmap(self._icon, str(t[state]), 24))
        self.icon_label.setAlignment(Qt.AlignCenter)
        self.icon_label.setStyleSheet(f"background: {t[soft]}; border-radius: {t['radius_md']}px;")
        self.title_label.setStyleSheet(f"color: {t['text']}; font-size: {t['font_subtitle']}pt; font-weight: {t['weight_semibold']}; background: transparent;")
        self.total_caption.setStyleSheet(f"color: {t['text_muted']}; font-size: {t['font_caption']}pt; background: transparent;")
        self.count_label.setStyleSheet(f"color: {t[state]}; font-size: {int(t['font_kpi']) + 13}pt; font-weight: {t['weight_semibold']}; background: transparent;")
        self.caption_label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;")
        self.action_label.setStyleSheet(f"color: {t['accent']}; font-size: {t['font_body']}pt; font-weight: {t['weight_semibold']}; background: transparent;")


class CardsDashboardPage(QWidget, Themed):
    """Stack: 0 = the two cards, 1 = a full-page detail view with a 'Back to Dashboard' button."""

    session_expired = Signal()

    def __init__(self, tokens: Tokens, api: ApiClient | None = None, runner: TaskRunner | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self._api, self._runner = api, runner
        self.setObjectName("cards_dashboard")
        self.loaded = False
        self._generation = 0
        self.stack = QStackedWidget()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.stack)

        # ---- home ----------------------------------------------------------------------------------------------------------------
        self.home = QScrollArea()
        self.home.setObjectName("cards_home")
        self.home.setWidgetResizable(True)
        self.home.setFrameShape(QFrame.NoFrame)
        self.home.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        canvas = QWidget()
        canvas.setObjectName("cards_canvas")
        wrap = QHBoxLayout(canvas)
        wrap.setContentsMargins(PAGE_PADDING, 16, PAGE_PADDING, 24)
        content = QWidget()
        content.setObjectName("cards_content")
        content.setMaximumWidth(CONTENT_MAX_WIDTH)
        wrap.addStretch(1)
        wrap.addWidget(content, 100)
        wrap.addStretch(1)
        col = QVBoxLayout(content)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(16)
        self.title_label = QLabel(HOME_TITLE)
        self.title_label.setObjectName("page_title")
        self.title_label.setTextFormat(Qt.PlainText)
        self.note_label = QLabel("Live counts from the last synchronisation. Click a card to see every record.")
        self.note_label.setTextFormat(Qt.PlainText)
        self.note_label.setWordWrap(True)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setAccessibleName("Refresh dashboard counts")
        self.refresh_button.clicked.connect(self.reload_counts)
        head = QHBoxLayout()
        head.addWidget(self.title_label, 1)
        head.addWidget(self.refresh_button, 0, Qt.AlignVCenter)
        col.addLayout(head)
        col.addWidget(self.note_label)
        self.grid = QGridLayout()
        self.grid.setSpacing(20)
        self.nem_card = DashboardCard(tokens, "nem", NEM_TITLE, "purchase", "overdue", NEM_CAPTION)
        self.qc_card = DashboardCard(tokens, "qc", QC_TITLE, "quality", "warning", QC_CAPTION_UNKNOWN)
        self.cards = (self.nem_card, self.qc_card)
        self.status = QLabel("")
        self.status.setObjectName("cards_status")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.hide()
        col.addLayout(self.grid)
        col.addWidget(self.status)
        col.addStretch(1)
        self.home.setWidget(canvas)
        self.stack.addWidget(self.home)
        self._narrow: bool | None = None
        self._layout_cards(False)

        # ---- detail ----------------------------------------------------------------------------------------------------------------
        self.detail_host = QWidget()
        host = QVBoxLayout(self.detail_host)
        host.setContentsMargins(PAGE_PADDING, 12, PAGE_PADDING, 0)
        host.setSpacing(4)
        self.back_button = QPushButton(BACK_TEXT)
        self.back_button.setObjectName("back_button")
        self.back_button.setAccessibleName("Back to Dashboard")
        self.back_button.clicked.connect(self.show_home)
        row = QHBoxLayout()
        row.addWidget(self.back_button, 0, Qt.AlignLeft)
        row.addStretch(1)
        host.addLayout(row)
        self.detail_stack = QStackedWidget()
        host.addWidget(self.detail_stack, 1)
        self.stack.addWidget(self.detail_host)
        self.nem_detail = DetailPage(tokens, NEM_TITLE, NemDelaysSection(tokens, api, runner))
        self.qc_detail = DetailPage(tokens, QC_TITLE, IncomingQcSection(tokens, api, runner))
        for page in (self.nem_detail, self.qc_detail):
            self.detail_stack.addWidget(page)
            page.session_expired.connect(self.session_expired)
        self.nem_card.clicked.connect(lambda: self.open_detail("nem"))
        self.qc_card.clicked.connect(lambda: self.open_detail("qc"))
        self._restyle()

    # ---- layout ------------------------------------------------------------------------------------------------------------------
    def _layout_cards(self, narrow: bool) -> None:
        if narrow == self._narrow:
            return
        self._narrow = narrow
        while self.grid.count():
            self.grid.takeAt(0)
        for i, card in enumerate(self.cards):
            self.grid.addWidget(card, i if narrow else 0, 0 if narrow else i)
        self.grid.setColumnStretch(0, 1)
        self.grid.setColumnStretch(1, 0 if narrow else 1)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._layout_cards(self.width() < NARROW_WIDTH)

    # ---- navigation ----------------------------------------------------------------------------------------------------------------
    @property
    def current_view(self) -> str:
        if self.stack.currentIndex() == 0:
            return "home"
        return "nem" if self.detail_stack.currentWidget() is self.nem_detail else "qc"

    def open_detail(self, key: str) -> None:
        page = self.nem_detail if key == "nem" else self.qc_detail
        self.detail_stack.setCurrentWidget(page)
        self.stack.setCurrentIndex(1)
        page.ensure_loaded()

    def show_home(self) -> None:
        self.stack.setCurrentIndex(0)
        self.reload_counts()

    # ---- live counts -----------------------------------------------------------------------------------------------------------------
    @property
    def connected(self) -> bool:
        return self._api is not None and self._runner is not None

    def ensure_loaded(self) -> None:
        if self.connected and not self.loaded:
            self.reload_counts()

    def invalidate(self) -> None:
        self._generation += 1
        for page in (self.nem_detail, self.qc_detail):
            page.invalidate()

    def reload_counts(self) -> None:
        if not self.connected:
            return
        self._generation += 1
        generation = self._generation
        self.loaded = True
        self.status.hide()
        self._failures = 0
        self._runner.submit(lambda: self._api.list_nem_delays(page=1, page_size=1),
                            lambda d: self._nem_ok(generation, d), lambda e: self._failed(generation, self.nem_card, e))
        self._runner.submit(lambda: self._api.list_incoming_qc_ready(page=1, page_size=1),
                            lambda d: self._qc_ok(generation, d), lambda e: self._failed(generation, self.qc_card, e))

    def _nem_ok(self, generation: int, data) -> None:
        if generation == self._generation:
            self.nem_card.set_count(data.total)

    def _qc_ok(self, generation: int, data) -> None:
        if generation == self._generation:
            self.qc_card.set_count(data.total, f"{data.reached_total:,} at 48 hours or more (dashboard-observed)")

    def _failed(self, generation: int, card: DashboardCard, exc: BaseException) -> None:
        if generation != self._generation:
            return
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
            return
        card.set_count(None)
        self.status.setText("Error: " + (exc.message if isinstance(exc, ApiError) else "Something went wrong.")
                            + " The affected card shows a dash. Use Refresh to try again.")
        self.status.show()

    def _restyle(self) -> None:
        t = self.tokens
        self.home.setStyleSheet(f"QScrollArea#cards_home {{ background: {t['bg']}; border: none; }} "
                                f"QWidget#cards_canvas, QWidget#cards_content {{ background: {t['bg']}; }}")
        self.detail_host.setStyleSheet(f"QWidget {{ background: {t['bg']}; }}")
        self.note_label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;")
        self.status.setStyleSheet(f"color: {t['overdue']}; font-size: {t['font_body']}pt; background: transparent;")
