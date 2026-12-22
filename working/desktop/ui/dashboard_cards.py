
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
from desktop.ui.gr_entries_section import GrEntriesSection
from desktop.ui.incoming_qc_section import IncomingQcSection
from desktop.ui.nem_delays_section import NemDelaysSection
from desktop.ui.responsive import CONTENT_MAX_WIDTH, PAGE_PADDING
from desktop.ui.stage_aging_section import StageAgingSection
from desktop.ui.widgets import Themed
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]

HOME_TITLE = "Odoo Dashboard"
NEM_TITLE = "PO Receipt NEM — Delayed Orders"
READY_TITLE = "Incoming QC NEM — Ready Receipts"
AGING_TITLE = "Incoming Quality Alert — Stage Aging"
NEM_CAPTION = "Ready receipts with a Delay Count of 5 or more"
READY_CAPTION = "Ready Incoming QC NEM receipts"
AGING_CAPTION = "Alerts in their current stage for 3 days or more"
GR_TITLE = "GR Entries — Pending 3+ Days"
GR_CAPTION = "Open GR entries created 3 days or more ago"
VIEW_DETAILS = "View Details →"
BACK_TEXT = "← Back to Dashboard"
UNAVAILABLE = "—"
FOUR_COLUMNS_FROM, TWO_COLUMNS_FROM = 1180, 600      # four cards in a row from this width, two per row from this one, otherwise one per row


class DashboardCard(QPushButton, Themed):
    """One compact clickable card: icon, title, live count, caption and 'View Details →'. Hover and keyboard focus are visible."""

    def __init__(self, tokens: Tokens, key: str, title: str, icon: str, state: str, caption: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.key, self._icon, self._state = key, icon, state
        self.setObjectName(f"card_{key}")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(128)
        self.setMaximumHeight(150)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAccessibleName(title)
        col = QVBoxLayout(self)
        col.setContentsMargins(18, 14, 18, 12)
        col.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(10)
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(32, 32)
        self.title_label = QLabel(title)
        self.title_label.setWordWrap(True)
        top.addWidget(self.icon_label, 0, Qt.AlignTop)
        top.addWidget(self.title_label, 1, Qt.AlignVCenter)
        col.addLayout(top)
        col.addStretch(1)
        figures = QHBoxLayout()
        figures.setSpacing(6)
        self.count_label = QLabel(UNAVAILABLE)
        self.total_caption = QLabel("Total")
        figures.addWidget(self.count_label, 0, Qt.AlignBottom)
        figures.addWidget(self.total_caption, 0, Qt.AlignBottom)
        figures.addStretch(1)
        self.caption_label = QLabel(caption)
        self.caption_label.setWordWrap(True)
        self.action_label = QLabel(VIEW_DETAILS)
        for label in (self.icon_label, self.title_label, self.total_caption, self.count_label, self.caption_label, self.action_label):
            label.setTextFormat(Qt.PlainText)
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
        col.addLayout(figures)
        col.addWidget(self.caption_label)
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
        name = f"QPushButton#{self.objectName()}"
        self.setStyleSheet(
            f"{name} {{ background: {t['surface']}; border: {t['border_width']}px solid {t['border']}; border-left: 4px solid {t[state]}; "
            f"border-radius: {t['radius_lg']}px; text-align: left; }} "
            f"{name}:hover {{ border: {t['border_width']}px solid {t[border]}; border-left: 4px solid {t[state]}; background: {t['surface_alt']}; }} "
            f"{name}:focus {{ border: {t['focus_width']}px solid {t['focus']}; border-left: 4px solid {t[state]}; }}")
        self.icon_label.setPixmap(icons.icon_pixmap(self._icon, str(t[state]), 20))
        self.icon_label.setAlignment(Qt.AlignCenter)
        self.icon_label.setStyleSheet(f"background: {t[soft]}; border-radius: {t['radius_md']}px;")
        self.title_label.setStyleSheet(f"color: {t['text']}; font-size: {t['font_body']}pt; font-weight: {t['weight_semibold']}; background: transparent;")
        self.total_caption.setStyleSheet(f"color: {t['text_muted']}; font-size: {t['font_caption']}pt; background: transparent;")
        self.count_label.setStyleSheet(f"color: {t[state]}; font-size: {int(t['font_kpi']) + 5}pt; font-weight: {t['weight_semibold']}; background: transparent;")
        self.caption_label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_caption']}pt; background: transparent;")
        self.action_label.setStyleSheet(f"color: {t['accent']}; font-size: {t['font_caption']}pt; font-weight: {t['weight_semibold']}; background: transparent;")


class CardsDashboardPage(QWidget, Themed):
    """Stack: 0 = the four cards, 1 = a full-page detail view with a 'Back to Dashboard' button."""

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
        self.ready_card = DashboardCard(tokens, "ready", READY_TITLE, "inventory", "warning", READY_CAPTION)
        self.aging_card = DashboardCard(tokens, "aging", AGING_TITLE, "quality", "overdue", AGING_CAPTION)
        self.gr_card = DashboardCard(tokens, "gr", GR_TITLE, "receipt", "normal", GR_CAPTION)
        self.cards = (self.nem_card, self.ready_card, self.aging_card, self.gr_card)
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
        self._columns: int | None = None
        self._layout_cards(4)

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
        self.ready_detail = DetailPage(tokens, READY_TITLE, IncomingQcSection(tokens, api, runner))
        self.aging_detail = DetailPage(tokens, AGING_TITLE, StageAgingSection(tokens, api, runner))
        self.gr_detail = DetailPage(tokens, GR_TITLE, GrEntriesSection(tokens, api, runner))
        self.details = {"nem": self.nem_detail, "ready": self.ready_detail, "aging": self.aging_detail, "gr": self.gr_detail}
        for page in self.details.values():
            self.detail_stack.addWidget(page)
            page.session_expired.connect(self.session_expired)
        self.nem_card.clicked.connect(lambda: self.open_detail("nem"))
        self.ready_card.clicked.connect(lambda: self.open_detail("ready"))
        self.aging_card.clicked.connect(lambda: self.open_detail("aging"))
        self.gr_card.clicked.connect(lambda: self.open_detail("gr"))
        self._restyle()

    # ---- layout ------------------------------------------------------------------------------------------------------------------
    def _layout_cards(self, columns: int) -> None:
        if columns == self._columns:
            return
        self._columns = columns
        while self.grid.count():
            self.grid.takeAt(0)
        for i, card in enumerate(self.cards):
            self.grid.addWidget(card, i // columns, i % columns)
        for c in range(4):
            self.grid.setColumnStretch(c, 1 if c < columns else 0)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        w = self.width()
        self._layout_cards(4 if w >= FOUR_COLUMNS_FROM else 2 if w >= TWO_COLUMNS_FROM else 1)

    # ---- navigation ----------------------------------------------------------------------------------------------------------------
    @property
    def current_view(self) -> str:
        if self.stack.currentIndex() == 0:
            return "home"
        return next(key for key, page in self.details.items() if page is self.detail_stack.currentWidget())

    def open_detail(self, key: str) -> None:
        page = self.details[key]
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
        for page in self.details.values():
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
                            lambda d: self._ready_ok(generation, d), lambda e: self._failed(generation, self.ready_card, e))
        self._runner.submit(lambda: self._api.list_incoming_qc_aging(page=1, page_size=1),
                            lambda d: self._aging_ok(generation, d), lambda e: self._failed(generation, self.aging_card, e))
        self._runner.submit(lambda: self._api.list_gr_pending(page=1, page_size=1),
                            lambda d: self._gr_ok(generation, d), lambda e: self._failed(generation, self.gr_card, e))

    def _nem_ok(self, generation: int, data) -> None:
        if generation == self._generation:
            self.nem_card.set_count(data.total)

    def _ready_ok(self, generation: int, data) -> None:
        if generation == self._generation:
            self.ready_card.set_count(data.total, f"{data.reached_total:,} at 48 hours or more (observed)")

    def _gr_ok(self, generation: int, data) -> None:
        if generation == self._generation:
            self.gr_card.set_count(data.total)

    def _aging_ok(self, generation: int, data) -> None:
        if generation == self._generation:
            self.aging_card.set_count(data.total)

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
