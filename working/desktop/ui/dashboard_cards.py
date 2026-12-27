from __future__ import annotations
import time
from datetime import date
from typing import Callable, Iterable, Mapping

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QFrame, QGraphicsDropShadowEffect, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy,
                               QStackedWidget, QVBoxLayout, QWidget)

from desktop.api.aging_models import NEVER_SYNCED
from desktop.api.material_return_models import NOT_SYNCED as RETURNS_NOT_SYNCED, OK as RETURNS_OK
from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.api.overview_models import NOT_SYNCED as LIST_NOT_SYNCED, SCHEDULED, READY_SINCE, STAGE_ENTRY, Overview, OverviewRecord
from desktop.api.purchase_models import validate_record_link
from desktop.api.sync_models import NOT_SYNCED as NEVER_READ, QUALITY, RECEIPTS, SYNCING, SyncStatus
from desktop.ui import motion
from desktop.ui.action_required import MODULES, UNKNOWN_AGE, ActionRequired
from desktop.ui.backorders_section import NOT_SYNCED as LINKS_NOT_SYNCED, BackordersSection
from desktop.ui.components import CountLabel, CrossFade, IconTile, RefreshButton, mix
from desktop.ui.detail_page import DetailPage
from desktop.ui.dropship_section import SYNC_FAILED as DROPSHIP_SYNC_FAILED, DropshipSection
from desktop.ui.formatting import long_date, parse_utc, stamp_ist
from desktop.ui.gr_entries_section import GrEntriesSection
from desktop.ui.incoming_qc_section import IncomingQcSection
from desktop.ui.kpi_strip import KpiStrip
from desktop.ui.material_returns_section import MaterialReturnsSection
from desktop.ui.nem_delays_section import NemDelaysSection
from desktop.ui.table_section import ANY, DASH, OPEN_TEXT, default_opener, duration_text
from desktop.ui.responsive import CONTENT_MAX_WIDTH, PAGE_PADDING
from desktop.ui.shell import ElidedLabel
from desktop.ui.stage_aging_section import NOT_RECORDED, NOT_SYNCED, SYNC_FAILED, StageAgingSection, sync_state
from desktop.ui.sync_status import PROBLEMS, look_of
from desktop.ui.widgets import StatusChip, Themed, _IconLabel
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]

HOME_TITLE = "Odoo Dashboard"
NEM_TITLE = "PO Receipt — Delayed Orders"
READY_TITLE = "Incoming QC — Ready Receipts"
AGING_TITLE = "Incoming Quality Alert — Stage Aging"
NEM_CAPTION = "Delay Count of 5 or more"
BACKORDER_TITLE = "PO Receipt — Backorders"
BACKORDER_CAPTION = "Pending for 48 hours or more"
READY_CAPTION = "Ready for more than 48 hours"
AGING_CAPTION = "In the current stage for 3 days or more"
GR_TITLE = "GR Entries — Pending 3+ Days"
GR_CAPTION = "Created 3 days or more ago"
DROPSHIP_TITLE = "NEI Dropship — Delayed Orders"
DROPSHIP_CAPTION = "24 h or more past the Scheduled Date"
RETURNS_TITLE = "Material Return to Store — Pending More Than 24 Hours"
RETURNS_CAPTION = "Created more than 24 hours ago"
RETURNS_NOT_CONFIRMED = "Check type"
VIEW_DETAILS = "View Details →"
BACK_TEXT = "← Back to Dashboard"
UNAVAILABLE = "—"
CLEAR_TEXT = "All clear"
# (width, cards per row): the first width that fits decides, so the six cards share one row, stand three and three, in pairs or in one column
COLUMNS_FROM = ((1680, 6), (860, 3), (600, 2), (0, 1))
CARD_HEIGHT = 150
OVERVIEW = "overview"                                    # the request that belongs to the key figures and the urgent records, not to a card
SUPPLIER_FROM = 760                                      # width of a row in 'Look at these first' from which it also names the supplier
IN_ACTION = "Listed in Action required"
RECOUNT_AFTER = 15 * 60                                  # seconds: records reach 48 hours, 3 days, ... without any change in the source system

class DashboardCard(QPushButton, Themed):
   
    def __init__(self, tokens: Tokens, key: str, title: str, icon: str, accent: str, caption: str, urgent: tuple[str, str],
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.key, self._accent, self._urgent = key, accent, urgent
        self.setObjectName(f"card_{key}")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFixedHeight(CARD_HEIGHT)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAccessibleName(title)
        col = QVBoxLayout(self)
        col.setContentsMargins(16, 14, 16, 14)
        col.setSpacing(0)
        top = QHBoxLayout()
        top.setSpacing(12)
        self.icon_label = IconTile(icon, accent, tokens)
        self.title_label = QLabel(title)
        self.title_label.setWordWrap(True)
        top.addWidget(self.icon_label, 0, Qt.AlignVCenter)
        top.addWidget(self.title_label, 1, Qt.AlignVCenter)
        col.addLayout(top)
        col.addStretch(1)
        figures = QHBoxLayout()
        figures.setSpacing(7)
        self.count_label = CountLabel(tokens)
        self.count_label.setText(UNAVAILABLE)
        self.unit_label = QLabel("records")
        self.unit_label.setContentsMargins(0, 0, 0, 5)
        self.chip = StatusChip(urgent[1], urgent[0], tokens)
        self.chip.hide()
        figures.addWidget(self.count_label, 0, Qt.AlignBottom)
        figures.addWidget(self.unit_label, 0, Qt.AlignBottom)
        figures.addStretch(1)
        figures.addWidget(self.chip, 0, Qt.AlignVCenter)
        col.addLayout(figures)
        col.addStretch(1)
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.caption_label = QLabel(caption)
        self.caption_label.setWordWrap(True)
        self.action_label = QLabel(VIEW_DETAILS)
        bottom.addWidget(self.caption_label, 1, Qt.AlignBottom)
        bottom.addWidget(self.action_label, 0, Qt.AlignBottom)
        col.addLayout(bottom)
        for label in (self.icon_label, self.title_label, self.count_label, self.unit_label, self.caption_label, self.action_label):
            label.setTextFormat(Qt.PlainText)
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.chip.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.count: int | None = None
        self._shadow = QGraphicsDropShadowEffect(self)
        self.setGraphicsEffect(self._shadow)
        self._lift = motion.Tween(self._lifted, int(tokens["motion_fast"]), parent=self)
        self._restyle()

    def set_loading(self) -> None:
        self.count_label.set_loading(True)

    def set_count(self, count: int | None, caption: str | None = None, urgent: bool | None = None) -> None:
        self.count = count
        self.count_label.set_value(count, UNAVAILABLE)
        if caption is not None:
            self.caption_label.setText(caption)
        self.unit_label.setText("record" if count == 1 else "records")
        self.setAccessibleDescription("" if count is None else f"{count} records")
        self.chip.setVisible(count is not None and (count == 0 or urgent is not False))
        if count is not None:
            self.chip.set_state(*(("normal", CLEAR_TEXT) if count == 0 else self._urgent))

    #  hover, press and focus 
    def enterEvent(self, event) -> None:  # noqa: N802
        self._lift.to(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._lift.to(1.0 if self.hasFocus() else 0.0)
        super().leaveEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802
        self._lift.to(1.0)
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._lift.to(1.0 if self.underMouse() else 0.0)
        super().focusOutEvent(event)

    def _lifted(self, amount: float) -> None:
        colour = QColor(str(self.tokens["shadow"]))
        colour.setAlpha(round((26 + 26 * amount) * (3.2 if QColor(str(self.tokens["bg"])).lightness() < 128 else 1)))
        self._shadow.setColor(colour)
        self._shadow.setBlurRadius(14 + 16 * amount)
        self._shadow.setOffset(0, 2 + 5 * amount)
        self.icon_label.set_emphasis(amount)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        t, amount = self.tokens, self._lift.value
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        radius = int(t["radius_lg"])
        p.setPen(QPen(mix(t["border"], t[f"{self._accent}_border"], amount), 1))
        p.setBrush(QColor(str(t["surface_alt" if self.isDown() else "surface"])))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        if amount > 0:                                                         # 'View Details' becomes a tinted button while hovered or focused
            tint = QColor(str(t["accent_soft"]))
            tint.setAlphaF(amount)
            p.setPen(Qt.NoPen)
            p.setBrush(tint)
            p.drawRoundedRect(QRectF(self.action_label.geometry()).adjusted(-8, -5, 8, 5), 8, 8)
        if self.hasFocus() and (self.window().testAttribute(Qt.WA_KeyboardFocusChange) or not self.underMouse()):
            p.setPen(QPen(QColor(str(t["focus"])), int(t["focus_width"])))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), radius, radius)
        p.end()

    def _restyle(self) -> None:
        t = self.tokens
        # painted by paintEvent; the rule only switches off the general button padding and minimum height, which would squeeze the card
        self.setStyleSheet(f"QPushButton#{self.objectName()} {{ border: none; padding: 0; min-height: {CARD_HEIGHT}px; max-height: {CARD_HEIGHT}px; }}")
        self.icon_label.set_tokens(t)
        self.count_label.set_tokens(t)
        css = lambda role, size, weight: (f"color: {t[role]}; font-size: {t[size]}pt; font-weight: {t[weight]}; background: transparent;")
        self.title_label.setStyleSheet(css("text", "font_body", "weight_semibold"))
        self.count_label.setStyleSheet(css("text", "font_count", "weight_bold"))
        self.unit_label.setStyleSheet(css("text_muted", "font_caption", "weight_regular"))
        self.caption_label.setStyleSheet(css("text_secondary", "font_caption", "weight_regular"))
        self.action_label.setStyleSheet(css("accent", "font_caption", "weight_semibold"))
        self._lifted(self._lift.value)

class FirstRecordRow(QWidget, Themed):
    """One list and its next record: the list's name above the reference, then company, supplier, the measure of that list and the link."""
    def __init__(self, tokens: Tokens, title: str, icon: str, accent: str, open_record: Callable[[], None], last: bool):
        super().__init__()
        self._init_theme(tokens)
        self._last = last
        self.setObjectName("first_record_row")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setMinimumHeight(62)
        row = QHBoxLayout(self)
        row.setContentsMargins(18, 8, 14, 8)
        row.setSpacing(14)
        self.icon = IconTile(icon, accent, tokens, 34, 18)
        self.name, self.reference, self.company, self.supplier, self.measure = (self._label(x) for x in (title, DASH, "", "", ""))
        names = QVBoxLayout()
        names.setSpacing(1)
        names.addWidget(self.name)
        names.addWidget(self.reference)
        self.button = QPushButton(OPEN_TEXT)
        self.button.setCursor(Qt.PointingHandCursor)
        self.button.setAccessibleName(f"{OPEN_TEXT}: {title}")
        self.button.setEnabled(False)
        self.button.clicked.connect(lambda: open_record())       # without the button's own "checked" value
        row.addWidget(self.icon, 0)
        row.addLayout(names, 3)
        self.company.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        self.company.setFixedWidth(36)
        for label, share in ((self.company, 0), (self.supplier, 4), (self.measure, 7)):
            row.addWidget(label, share)
        row.addWidget(self.button, 0)
        self._restyle()

    @staticmethod
    def _label(text: str) -> ElidedLabel:
        label = ElidedLabel(text)
        label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        return label

    def show_record(self, reference: str, company: str, supplier: str, measure: str, can_open: bool) -> None:
        self.reference.setText(reference)
        self.company.setText(company)
        self.supplier.setText(supplier)
        self.measure.setText(measure)
        self.button.setEnabled(can_open)
        self._paint_reference(bool(measure))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.supplier.setVisible(self.width() >= SUPPLIER_FROM)      # in a small window the reference and the measure need the room

    def show_state(self, words: str) -> None:            # there is no record to show, and why
        self.show_record(words, "", "", "", False)

    def _paint_reference(self, record: bool) -> None:
        t = self.tokens
        self.reference.setStyleSheet(f"color: {t['text' if record else 'text_secondary']}; font-size: {t['font_body']}pt; "
                                     f"font-weight: {t['weight_semibold' if record else 'weight_regular']}; background: transparent; border: none;")

    def _restyle(self) -> None:
        t = self.tokens
        line = "none" if self._last else f"{t['border_width']}px solid {t['divider']}"
        self.icon.set_tokens(t)
        self.setStyleSheet(f"QWidget#first_record_row {{ background: transparent; border: none; border-bottom: {line}; }} "
                           f"QWidget#first_record_row:hover {{ background: {t['row_hover']}; }}")
        for label, role, size, weight in ((self.name, "text_muted", "font_caption", "weight_medium"), (self.company, "text_secondary", "font_body", "weight_medium"),
                                          (self.supplier, "text_secondary", "font_body", "weight_regular"), (self.measure, "text", "font_body", "weight_medium")):
            label.setStyleSheet(f"color: {t[role]}; font-size: {t[size]}pt; font-weight: {t[weight]}; background: transparent; border: none;")
        self._paint_reference(bool(self.measure.text()))

class CardsDashboardPage(QWidget, Themed):
    session_expired = Signal()
    view_changed = Signal(str)                           # "home" or a card key
    count_changed = Signal(str, object)                  # card key, count or None
    sync_requested = Signal()                            # a Refresh button was pressed

    def __init__(self, tokens: Tokens, api: ApiClient | None = None, runner: TaskRunner | None = None, parent: QWidget | None = None,
                 *, username: str = "", opener: Callable[[str], bool] = default_opener):
        super().__init__(parent)
        self._init_theme(tokens)
        self._api, self._runner, self._opener = api, runner, opener
        self.setObjectName("cards_dashboard")
        self.loaded = False
        self._generation = 0
        self._waiting = 0                                # count requests of the current round that have not answered yet
        self._closed = False                             # the window is going away; late answers no longer matter
        self._broken: set[str] = set()                   # cards whose last request failed
        self._quiet = False                              # the running round is a background refresh
        self._missed: set[str] = set()                   # cards with newer data that could not be read yet
        self._counted_at = 0.0
        self._as_of: dict[str, str | None] = {}
        self._last_sync: str | None = None               # as the service last reported it
        self._overview: Overview | None = None
        self._states: dict[str, str] = {}                # card key -> why its list is empty; no entry while it lists records
        self._sync_problem: tuple[str, str] | None = None        # words and colour role, while the sync needs attention
        self.stack = QStackedWidget()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.stack)
        self._build_home(tokens, username)
        self._build_details(tokens, api, runner)
        self._clock = QTimer(self)                       # the date on screen stays right when the window is open overnight
        self._clock.setInterval(60_000)
        self._clock.timeout.connect(self._show_date)
        self._clock.start()
        self._show_date()
        self._show_sync()
        self._restyle()

    #  home 
    @staticmethod
    def _plain(text: str, name: str, wrap: bool = False) -> QLabel:
        label = QLabel(text)
        label.setObjectName(name)
        label.setTextFormat(Qt.PlainText)
        label.setWordWrap(wrap)
        return label

    def _build_home(self, tokens: Tokens, username: str) -> None:
        self.home = QScrollArea()
        self.home.setObjectName("cards_home")
        self.home.setWidgetResizable(True)
        self.home.setFrameShape(QFrame.NoFrame)
        self.home.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        canvas = QWidget()
        canvas.setObjectName("cards_canvas")
        wrap = QHBoxLayout(canvas)
        wrap.setContentsMargins(PAGE_PADDING, 22, PAGE_PADDING, 28)
        content = QWidget()
        content.setObjectName("cards_content")
        content.setMaximumWidth(CONTENT_MAX_WIDTH)
        wrap.addStretch(1)
        wrap.addWidget(content, 100)
        wrap.addStretch(1)
        col = QVBoxLayout(content)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(22)

        head = QHBoxLayout()
        head.setSpacing(16)
        words = QVBoxLayout()
        words.setSpacing(3)
        self.welcome_label = self._plain(f"Welcome back, {username}" if username else "Welcome back", "welcome")
        self.title_label = self._plain(HOME_TITLE, "page_title")
        self.note_label = self._plain("Counts from the last synchronisation. Click a card for its records.", "home_note", True)
        for label in (self.welcome_label, self.title_label, self.note_label):
            words.addWidget(label)
        facts = QVBoxLayout()
        facts.setSpacing(8)
        facts.addStretch(1)
        self.date_label, self.sync_label = self._plain("", "home_date"), self._plain("", "home_sync")
        self.date_line, self.sync_line, self._sync_icon = QWidget(), QWidget(), _IconLabel("warning", "warning", 16, tokens)
        for holder, icon, label in ((self.date_line, _IconLabel("calendar", "text_muted", 16, tokens), self.date_label), (self.sync_line, self._sync_icon, self.sync_label)):
            line = QHBoxLayout(holder)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(8)
            line.addWidget(icon, 0)
            line.addWidget(label, 1)
            facts.addWidget(holder)
        self.sync_line.hide()                            # the sync works in the background; only a problem is worth a place here
        facts.addStretch(1)
        self.refresh_button = RefreshButton(tokens, "Refresh dashboard counts")
        self.refresh_button.clicked.connect(self._refresh_clicked)
        head.addLayout(words, 1)
        head.addLayout(facts, 0)
        head.addSpacing(8)
        head.addWidget(self.refresh_button, 0, Qt.AlignVCenter)
        col.addLayout(head)

        self.grid = QGridLayout()
        self.grid.setSpacing(18)
        self.nem_card = DashboardCard(tokens, "nem", NEM_TITLE, "truck", "coral", NEM_CAPTION, ("overdue", "Delayed"))
        self.backorder_card = DashboardCard(tokens, "backorder", BACKORDER_TITLE, "follow_up", "coral", BACKORDER_CAPTION, ("warning", "Past 48 h"))
        self.ready_card = DashboardCard(tokens, "ready", READY_TITLE, "inventory", "amber", READY_CAPTION, ("warning", "Past 48 h"))
        self.aging_card = DashboardCard(tokens, "aging", AGING_TITLE, "alert_shield", "rose", AGING_CAPTION, ("overdue", "Aging"))
        self.gr_card = DashboardCard(tokens, "gr", GR_TITLE, "receipt", "emerald", GR_CAPTION, ("warning", "Pending"))
        self.dropship_card = DashboardCard(tokens, "dropship", DROPSHIP_TITLE, "purchase", "amber", DROPSHIP_CAPTION, ("warning", "Past 24 h"))
        self.returns_card = DashboardCard(tokens, "returns", RETURNS_TITLE, "inventory", "emerald", RETURNS_CAPTION, ("warning", "Past 24 h"))
        self.cards = (self.nem_card, self.backorder_card, self.ready_card, self.aging_card, self.gr_card, self.dropship_card, self.returns_card)
        self.status = self._plain("", "cards_status", True)
        self.status.hide()
        self.kpis = KpiStrip(tokens, {card.key: card.title_label.text() for card in self.cards})
        self.kpis.chosen.connect(lambda key, group: self.open_detail(key, group=group))
        self.action = ActionRequired(tokens)
        self.action.details_requested.connect(lambda key, reference: self.open_detail(key, reference=reference))
        col.addWidget(self.status)
        col.addWidget(self.kpis)
        col.addWidget(self.action)
        col.addLayout(self.grid)

        self.first_panel = QFrame()
        self.first_panel.setObjectName("first_records")
        panel = QVBoxLayout(self.first_panel)
        panel.setContentsMargins(1, 14, 1, 4)
        panel.setSpacing(0)
        titles = QVBoxLayout()
        titles.setContentsMargins(18, 0, 18, 10)
        titles.setSpacing(2)
        self.first_title = self._plain("Look at these first", "first_title")
        self.first_note = self._plain("The next record of each list, in the list's own order. Records in Action required are not repeated here.", "first_note", True)
        titles.addWidget(self.first_title)
        titles.addWidget(self.first_note)
        panel.addLayout(titles)
        self.first_rows: dict[str, FirstRecordRow] = {}
        for i, (key, icon, accent) in enumerate((("nem", "truck", "coral"), ("backorder", "follow_up", "coral"), ("ready", "inventory", "amber"), ("aging", "alert_shield", "rose"),
                                                 ("gr", "receipt", "emerald"), ("dropship", "purchase", "amber"), ("returns", "inventory", "emerald"))):
            self.first_rows[key] = FirstRecordRow(tokens, MODULES[key], icon, accent, lambda k=key: self.open_first(k), last=i == 6)
            panel.addWidget(self.first_rows[key])
        col.addWidget(self.first_panel)
        col.addStretch(1)
        self.home.setWidget(canvas)
        self.stack.addWidget(self.home)
        self._columns: int | None = None
        self._layout_cards(3)

    #  details 
    def _build_details(self, tokens: Tokens, api: ApiClient | None, runner: TaskRunner | None) -> None:
        self.detail_host = QWidget()
        self.detail_host.setObjectName("detail_host")
        host = QVBoxLayout(self.detail_host)
        host.setContentsMargins(0, 12, 0, 0)
        host.setSpacing(6)
        self.back_button = QPushButton(BACK_TEXT)
        self.back_button.setObjectName("back_button")
        self.back_button.setAccessibleName("Back to Dashboard")
        self.back_button.setCursor(Qt.PointingHandCursor)
        self.back_button.clicked.connect(self.show_home)
        self.trail = self._plain("", "breadcrumb")
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self.back_button, 0)
        row.addWidget(self.trail, 1)
        trail_bar = QWidget()
        trail_bar.setMaximumWidth(CONTENT_MAX_WIDTH + 2 * PAGE_PADDING)
        row.setContentsMargins(PAGE_PADDING - 8, 0, PAGE_PADDING, 0)
        trail_bar.setLayout(row)
        centred = QHBoxLayout()
        centred.addStretch(1)
        centred.addWidget(trail_bar, 100)
        centred.addStretch(1)
        host.addLayout(centred)
        self.detail_stack = QStackedWidget()
        host.addWidget(self.detail_stack, 1)
        self.stack.addWidget(self.detail_host)
        self.nem_detail = DetailPage(tokens, NEM_TITLE, NemDelaysSection(tokens, api, runner), icon="truck", accent="coral")
        self.backorder_detail = DetailPage(tokens, BACKORDER_TITLE, BackordersSection(tokens, api, runner), icon="follow_up", accent="coral")
        self.ready_detail = DetailPage(tokens, READY_TITLE, IncomingQcSection(tokens, api, runner), icon="inventory", accent="amber")
        self.aging_detail = DetailPage(tokens, AGING_TITLE, StageAgingSection(tokens, api, runner), icon="alert_shield", accent="rose")
        self.gr_detail = DetailPage(tokens, GR_TITLE, GrEntriesSection(tokens, api, runner), icon="receipt", accent="emerald")
        self.dropship_detail = DetailPage(tokens, DROPSHIP_TITLE, DropshipSection(tokens, api, runner), icon="purchase", accent="amber")
        self.returns_detail = DetailPage(tokens, RETURNS_TITLE, MaterialReturnsSection(tokens, api, runner), icon="inventory", accent="emerald")
        self.details = {"nem": self.nem_detail, "backorder": self.backorder_detail, "ready": self.ready_detail, "aging": self.aging_detail, "gr": self.gr_detail,
                        "dropship": self.dropship_detail, "returns": self.returns_detail}
        for page in self.details.values():
            self.detail_stack.addWidget(page)
            page.session_expired.connect(self.session_expired)
            page.section.refresh_button.clicked.connect(lambda _=False: self.sync_requested.emit())
        for card in self.cards:
            card.clicked.connect(lambda _=False, key=card.key: self.open_detail(key))

    #  layout 
    def _layout_cards(self, columns: int) -> None:
        if columns == self._columns:
            return
        self._columns = columns
        while self.grid.count():
            self.grid.takeAt(0)
        for i, card in enumerate(self.cards):
            self.grid.addWidget(card, i // columns, i % columns)
        for c in range(6):
            self.grid.setColumnStretch(c, 1 if c < columns else 0)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        w = self.width()
        self._layout_cards(next(columns for width, columns in COLUMNS_FROM if w >= width))
        self.kpis.fit(w)

    #  navigation 
    @property
    def current_view(self) -> str:
        if self.stack.currentIndex() == 0:
            return "home"
        return next(key for key, page in self.details.items() if page is self.detail_stack.currentWidget())

    def open_detail(self, key: str, *, reference: str = "", group: str = ANY) -> None:
        """The full list; or, asked from this page, one record of it or one of its groups. That choice ends when the list is opened again."""
        page = self.details[key]
        if reference or group != ANY:
            page.filters.preset(reference, group)
        else:
            page.filters.drop_preset()
        fade = CrossFade.over(self.stack) if self.current_view != key else None
        self.detail_stack.setCurrentWidget(page)
        self.trail.setText(f"Dashboard   ›   {page.title_label.text()}")
        self.stack.setCurrentIndex(1)
        if fade is not None:
            fade.begin()
        page.ensure_loaded()
        self.view_changed.emit(key)

    def show_home(self) -> None:
        fade = CrossFade.over(self.stack) if self.current_view != "home" else None
        self.stack.setCurrentIndex(0)
        if fade is not None:
            fade.begin()
        self.view_changed.emit("home")
        self.reload_counts()

    def open_first(self, key: str) -> bool:
        record = self._first_of(key)
        if record is None or not self.first_rows[key].button.isEnabled():
            return False
        checked = validate_record_link(record.link, record.id, self._overview.link.base, record.model)
        return bool(self._opener(checked)) if checked is not None else False

    #  live counts 
    @property
    def connected(self) -> bool:
        return self._api is not None and self._runner is not None

    def ensure_loaded(self) -> None:
        if self.connected and not self.loaded:
            self.reload_counts()

    def invalidate(self) -> None:
        self._closed = True
        self._generation += 1
        self._clock.stop()
        self.refresh_button.finish(ok=False)
        for page in self.details.values():
            page.invalidate()

    def _refresh_clicked(self) -> None:
        self.reload_counts()                                     # the stored data at once; a new sync follows when the service allows it
        self.sync_requested.emit()

    def reload_counts(self) -> None:
        if not self.connected:
            return
        self.loaded = True
        self.status.hide()
        self._broken.clear()
        self._missed.clear()
        self.refresh_button.begin()
        self._show_date()
        for card in self.cards:
            card.set_loading()
        self.action.show_loading()
        self._count({card.key for card in self.cards}, quiet=False)

    def refresh_areas(self, areas: Iterable[str]) -> None:
        areas = set(areas)
        self._refresh_quietly({key for key in self.details if (QUALITY if key == "aging" else RECEIPTS) in areas})

    def catch_up(self) -> None:
        page = self.details.get(self.current_view)
        if self.loaded and time.monotonic() - self._counted_at > RECOUNT_AFTER:
            self._refresh_quietly(set(self.details))
        elif page is not None and page.section.outdated:
            page.section.refresh_quietly()
        self._count_missed()

    def _refresh_quietly(self, keys: set[str]) -> None:
        if not self.connected or not self.loaded:
            return
        for key in keys:
            section = self.details[key].section
            section.refresh_quietly() if key == self.current_view else section.mark_outdated()
        self._missed |= keys
        self._count_missed()

    def _count_missed(self) -> None:
        if self._missed and self._waiting <= 0 and self.connected:
            keys, self._missed = self._missed, set()
            self._count(keys, quiet=True)

    def _count(self, keys: set[str], quiet: bool) -> None:
        self._generation += 1
        generation = self._generation
        keys = keys | {OVERVIEW}                                 # its figures are made of all lists, so they follow every change
        self._quiet, self._waiting = quiet, len(keys)
        if len(keys) == len(self.cards) + 1:
            self._counted_at = time.monotonic()
        for card, fetch in ((self.nem_card, self._api.list_nem_delays), (self.backorder_card, self._api.list_backorders), (self.ready_card, self._api.list_incoming_qc_ready),
                            (self.aging_card, self._api.list_incoming_qc_aging), (self.gr_card, self._api.list_gr_pending),
                            (self.dropship_card, self._api.list_dropship_delayed), (self.returns_card, self._api.list_material_returns)):
            if card.key not in keys:
                continue
            self._runner.submit(lambda fetch=fetch: fetch(page=1, page_size=1),
                                lambda data, card=card: self._counted(generation, card, data),
                                lambda exc, card=card: self._failed(generation, card, exc))
        self._runner.submit(self._api.get_overview, lambda data: self._overview_arrived(generation, data), lambda exc: self._overview_failed(generation, exc))

    #  the overview: key figures, urgent records and the next record of each list
    def _overview_arrived(self, generation: int, data: Overview) -> None:
        if generation != self._generation:
            return
        self._overview = data
        self._broken.discard(OVERVIEW)
        self.kpis.show_overview(data)
        self.action.show_overview(data)
        self._show_first_rows()
        self._answered()

    def _overview_failed(self, generation: int, exc: BaseException) -> None:
        if self._ended(exc) or generation != self._generation:
            return
        if self._quiet:
            self._missed.add(OVERVIEW)
        else:
            self._broken.add(OVERVIEW)
            self._overview = None
            self.kpis.show_failure()
            self.action.show_failure(exc.message if isinstance(exc, ApiError) else "Something went wrong.")
            self._show_first_rows()
        self._answered()

    def _first_of(self, key: str) -> OverviewRecord | None:
        return self._overview.list_of(key).first if self._overview is not None else None

    def _show_first_rows(self, keys: Iterable[str] | None = None) -> None:
        for key in self.first_rows if keys is None else keys:
            row, record = self.first_rows[key], self._first_of(key)
            if key in self._broken or OVERVIEW in self._broken:
                row.show_state("Not available")
            elif key in self._states:                            # what the list itself says about being empty
                row.show_state(self._states[key])
            elif self._overview is None:
                row.show_state(DASH)
            elif record is None:
                found = self._overview.list_of(key)
                row.show_state(IN_ACTION if found.total else LINKS_NOT_SYNCED if found.problem == LIST_NOT_SYNCED else "Nothing waiting")
            else:
                row.show_record(record.number or "No number", record.company or DASH, record.supplier or ("" if key == "returns" else "No supplier"),
                                self._measure(record), record.link is not None)

    def _counted(self, generation: int, card: DashboardCard, data) -> None:
        if generation != self._generation:
            return
        if card is self.ready_card:
            hidden = data.unverified_total
            card.set_count(data.total, f"Over 48 h · {hidden:,} unverified" if hidden else "Ready over 48 hours", urgent=data.total > 0)
            if hidden and not data.total:
                card.chip.hide()                                # nothing verified yet is not the same as "all clear"
        elif card is self.aging_card:
            self._count_aging(data)
        elif card in (self.backorder_card, self.dropship_card) and not data.synced:
            card.set_count(data.total or None, "Run the receipt sync")
            card.chip.setVisible(True)
            card.chip.set_state("info", LINKS_NOT_SYNCED)
        elif card is self.dropship_card:
            self._count_dropship(data)
        elif card is self.returns_card:
            self._count_returns(data)
        else:
            card.set_count(data.total, BACKORDER_CAPTION if card is self.backorder_card else None)
        self._arrived(card, data)

    def _count_dropship(self, data) -> None:
        card = self.dropship_card
        if data.last_failed:                                     # an incomplete sync must not look like an up-to-date list or "all clear"
            card.set_count(data.total, "Sync failed · list may be out of date")
            if not data.total:
                card.chip.set_state("overdue", DROPSHIP_SYNC_FAILED)
            return
        oldest = f" · oldest {duration_text(data.oldest_seconds)}" if data.oldest_seconds is not None else ""
        card.set_count(data.total, f"24 h or more overdue{oldest}" if oldest else DROPSHIP_CAPTION)

    def _count_returns(self, data) -> None:
        unreadable = f" · {data.unreadable:,} unreadable" if data.unreadable else ""
        words = lambda total, check: (f"{total:,}" if check == RETURNS_OK else f"{total:,} so far" if total
                                      else "not synced yet" if check == RETURNS_NOT_SYNCED else "type not confirmed")
        card, state = self.returns_card, self._receipt_state(self.returns_card, data)
        card.set_count(data.total if state is None else data.total or None,
                       f"NEI {words(data.nei_total, data.nei_check)} · NEM {words(data.nem_total, data.nem_check)}{unreadable}")
        if state is not None:                                    # a count that may not be complete must not look final or "all clear"
            card.chip.setVisible(True)
            card.chip.set_state("info", state)
        elif data.unreadable and not data.total:
            card.chip.hide()                                     # an order that cannot be judged is not the same as "all clear"

    def _count_aging(self, data) -> None:
        card, (state, names, failed) = self.aging_card, sync_state(data.sync)
        nothing_read = not data.total and state == NOT_SYNCED and all(s.synced == NEVER_SYNCED for s in data.sync)
        caption = {None: AGING_CAPTION, NOT_SYNCED: f"{names}: not synced yet" + (" · last sync failed" if failed else ""),
                   SYNC_FAILED: "Sync failed · list may be out of date",
                   NOT_RECORDED: AGING_CAPTION if data.total else f"{names}: sync status not recorded"}[state]
        card.set_count(None if nothing_read else data.total, caption)
        if data.total or state is None:
            return
        card.chip.setVisible(state != NOT_RECORDED)
        if state != NOT_RECORDED:
            card.chip.set_state("info" if state == NOT_SYNCED else "overdue", state)

    @staticmethod
    def _measure(record: OverviewRecord) -> str:
        age = UNKNOWN_AGE if record.age_seconds is None else duration_text(record.age_seconds)
        if record.delay_count is not None:                       # two separate figures: Odoo's own count, and the age since the order was created
            return f"Delay Count {record.delay_count:,}  ·  Order age {age[:1].lower() + age[1:]}"
        if record.age_from == STAGE_ENTRY:
            return f"{age} in {record.status}" + ("" if record.verified else " (Unverified)")
        return age + {READY_SINCE: " in Ready (verified)", SCHEDULED: " overdue"}.get(record.age_from, " pending")

    def _arrived(self, card: DashboardCard, data) -> None:
        self._as_of[card.key] = data.as_of
        partial = card is self.returns_card and data.problem is not None         # a bare number in the sidebar would look final
        self.count_changed.emit(card.key, None if partial else card.count)
        if data.items:
            self._states.pop(card.key, None)
        else:
            self._states[card.key] = (sync_state(data.sync)[0] if card is self.aging_card else self._receipt_state(card, data)) or "Nothing waiting"
        self._broken.discard(card.key)
        if not self._broken:
            self.status.hide()
        self._show_first_rows([card.key])
        self._answered()

    def _receipt_state(self, card: DashboardCard, data) -> str | None:       # why an empty list may not mean "nothing waiting"
        if card is self.returns_card:
            return {None: None, RETURNS_NOT_SYNCED: LINKS_NOT_SYNCED}.get(data.problem, RETURNS_NOT_CONFIRMED)
        if card not in (self.backorder_card, self.dropship_card):
            return None
        if not data.synced:
            return LINKS_NOT_SYNCED
        return DROPSHIP_SYNC_FAILED if card is self.dropship_card and data.last_failed else None

    def _ended(self, exc: BaseException) -> bool:
        """Only the first refused request says that the session has ended, so it counts even when it belongs to an earlier round."""
        if not isinstance(exc, SessionExpired):
            return False
        if not self._closed:
            self.session_expired.emit()
        return True

    def _failed(self, generation: int, card: DashboardCard, exc: BaseException) -> None:
        if self._ended(exc) or generation != self._generation:
            return
        if self._quiet:                                          # the figures on screen stay; they are read again at the next occasion
            self._missed.add(card.key)
            self._answered()
            return
        self._broken.add(card.key)
        self._as_of.pop(card.key, None)
        self._show_first_rows([card.key])
        card.set_count(None, RETURNS_CAPTION if card is self.returns_card else None)      # no company counts next to a dash
        self.count_changed.emit(card.key, None)
        self.status.setText("Error: " + (exc.message if isinstance(exc, ApiError) else "Something went wrong.")
                            + " The affected card shows a dash. Use Refresh to try again.")
        self.status.show()
        self._answered()

    def _answered(self) -> None:
        self._waiting -= 1
        self._show_sync()
        if self._waiting <= 0 and not self._quiet:
            self.refresh_button.finish(ok=not self._broken)
            self._count_missed()

    #  date and synchronisation 
    def _show_date(self) -> None:
        self.date_label.setText(long_date(date.today()))

    def show_sync(self, status: SyncStatus | None) -> None:
        """What the service reports about the sync. The time also moves on when a sync found nothing new and no card had to be read again."""
        if status is not None:
            self._last_sync = status.last_success
        if status is None or status.state != SYNCING:            # while a new attempt runs, a problem stays visible until it is solved
            words, role, _icon = look_of(status)
            self._sync_problem = (words, role) if role in PROBLEMS or (status is not None and status.state == NEVER_READ) else None
        self._show_sync()

    def _show_sync(self) -> None:
        known = {card: self._as_of[card.key] for card in self.cards if card.key in self._as_of}
        times = [t for t in known.values() if parse_utc(t) is not None]
        if not known:
            self.sync_label.setText("Last synchronised: not known yet")
        elif len(times) < len(known):
            self.sync_label.setText("Not fully synchronised yet")
        else:
            newest = max(min(times), self._last_sync) if parse_utc(self._last_sync) is not None else min(times)      # same fixed format: text order is time order
            self.sync_label.setText(f"Last synchronised {stamp_ist(newest)}")
        problem = self._sync_problem
        if problem is not None:
            self.sync_label.setText(f"{problem[0]}  ·  {self.sync_label.text()}" if times else problem[0])
        incomplete = bool(known) and len(times) < len(known)
        self._sync_icon.set_icon("warning", problem[1] if problem is not None and problem[1] in PROBLEMS else "warning")
        self.sync_line.setVisible(problem is not None or incomplete)             # hidden while everything works
        self.sync_label.setToolTip("\n".join(f"{card.title_label.text()}: {stamp_ist(t) or 'never'}" for card, t in known.items()))

    def _restyle(self) -> None:
        t = self.tokens
        self.home.setStyleSheet(f"QScrollArea#cards_home {{ background: {t['bg']}; border: none; }} "
                                f"QWidget#cards_canvas, QWidget#cards_content {{ background: {t['bg']}; }} "
                                f"QFrame#first_records {{ background: {t['surface']}; border: {t['border_width']}px solid {t['border']}; "
                                f"border-radius: {t['radius_lg']}px; }}")
        self.detail_host.setStyleSheet(
            f"QWidget#detail_host {{ background: {t['bg']}; }} "
            f"QPushButton#back_button {{ background: transparent; color: {t['accent']}; border: {t['border_width']}px solid transparent; padding: 0 {t['space_2']}px; }} "
            f"QPushButton#back_button:hover {{ background: {t['accent_soft']}; }} "
            f"QPushButton#back_button:focus {{ border: {t['focus_width']}px solid {t['focus']}; }}")
        css = lambda role, size, weight="weight_regular": f"color: {t[role]}; font-size: {t[size]}pt; font-weight: {t[weight]}; background: transparent;"
        self.welcome_label.setStyleSheet(css("text_secondary", "font_body", "weight_medium"))
        self.first_title.setStyleSheet(css("text", "font_subtitle", "weight_semibold"))
        for label in (self.note_label, self.first_note, self.trail):
            label.setStyleSheet(css("text_muted", "font_body" if label is self.note_label else "font_caption"))
        for label in (self.date_label, self.sync_label):
            label.setStyleSheet(css("text_secondary", "font_body"))
        self.status.setStyleSheet(f"color: {t['overdue']}; background: {t['overdue_soft']}; border: {t['border_width']}px solid {t['overdue_border']}; "
                                  f"border-radius: {t['radius_md']}px; padding: 8px 12px; font-size: {t['font_body']}pt;")
