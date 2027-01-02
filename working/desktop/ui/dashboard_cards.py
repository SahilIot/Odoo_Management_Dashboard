from __future__ import annotations
import time
from datetime import date
from typing import Iterable, Mapping

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QFrame, QGraphicsDropShadowEffect, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy,
                               QStackedWidget, QVBoxLayout, QWidget)

from desktop.api.aging_models import NEVER_SYNCED
from desktop.api.material_return_models import NOT_SYNCED as RETURNS_NOT_SYNCED, OK as RETURNS_OK
from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, ConnectionFailed, PermissionDenied, SessionExpired
from desktop.api.overview_models import Overview
from desktop.api.sync_models import ORDERS, QUALITY, RECEIPTS, SyncStatus
from desktop.navigation import OPERATIONS
from desktop.ui import motion
from desktop.ui.backorders_section import NOT_SYNCED as LINKS_NOT_SYNCED, BackordersSection
from desktop.ui.components import CountLabel, CrossFade, IconTile, RefreshButton, mix
from desktop.ui.detail_page import DetailPage
from desktop.ui.dropship_section import SYNC_FAILED as DROPSHIP_SYNC_FAILED, DropshipSection
from desktop.ui.formatting import long_date, parse_utc, stamp_ist
from desktop.ui.freshness import FreshnessBar, limits, utc_now
from desktop.ui.gr_entries_section import GrEntriesSection
from desktop.ui.incoming_qc_section import IncomingQcSection
from desktop.ui.job_work_section import JobWorkSection
from desktop.ui.kpi_strip import KpiStrip
from desktop.ui.material_returns_section import MaterialReturnsSection
from desktop.ui.nem_delays_section import NemDelaysSection
from desktop.ui.overdue_rfqs_section import OverdueRfqsSection
from desktop.ui.project_feed import ProjectFeed
from desktop.ui.projects_page import TITLE as PROJECTS_TITLE, plural
from desktop.ui.table_section import ANY, duration_text
from desktop.ui.responsive import CONTENT_MAX_WIDTH, PAGE_PADDING
from desktop.ui.stage_aging_section import NOT_RECORDED, NOT_SYNCED, SYNC_FAILED, StageAgingSection, sync_state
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
RFQ_TITLE = "Overdue RFQs"
RFQ_CAPTION = "RFQ or RFQ Sent for 72 hours or more"
RFQ_FIRST_READ = "Waiting for the first purchase order sync"
JOB_WORK_TITLE = "JW Out"
JOB_WORK_CAPTION = "Ready for 72 hours or more"
JOB_WORK_FIRST_READ = "Waiting for the first job work sync"
RETURNS_NOT_CONFIRMED = "Check type"
PROJECTS_CAPTION = "Pending tasks by stage"
VIEW_DETAILS = "View Details →"
BACK_TEXT = "← Back to Dashboard"
UNAVAILABLE = "—"
CLEAR_TEXT = "All clear"
# (width, cards per row): the first width that fits decides. Four in a row stand exactly below the four key figures.
COLUMNS_FROM = ((1000, 4), (860, 3), (600, 2), (0, 1))
CARD_HEIGHT = 176
OVERVIEW = "overview"                                    # the one request that answers for the key figures and all cards
AREA_OF = {"aging": QUALITY, "rfq": ORDERS}                 # every other list is made from the receipts
MODULES = {o.key: o.title for o in OPERATIONS}           # the names of the lists in the sidebar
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
        self.caption_label = QLabel(caption)
        self.caption_label.setWordWrap(True)
        self.action_label = QLabel(VIEW_DETAILS)
        col.addWidget(self.caption_label)                # the whole width: in a row of four most captions still need one line
        col.addSpacing(7)
        col.addWidget(self.action_label, 0, Qt.AlignLeft)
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

    def set_never_read(self, caption: str) -> None:      # nothing was ever read: neither "0" nor "all clear"
        self.set_count(None, caption)
        self.chip.setVisible(True)
        self.chip.set_state("info", LINKS_NOT_SYNCED)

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
        self.fit_figures()

    def fit_figures(self) -> None:                      # beside a long number "records" gives way, so that the label next to it is never cut
        chip = self.chip.sizeHint().width() + 7 if not self.chip.isHidden() else 0
        self.unit_label.setVisible(self.count_label.sizeHint().width() + 7 + self.unit_label.sizeHint().width() + 7 + chip <= self.contentsRect().width() - 32)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.fit_figures()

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

class CardsDashboardPage(QWidget, Themed):
    session_expired = Signal()
    view_changed = Signal(str)                           # "home" or a card key
    count_changed = Signal(str, object)                  # card key, count or None
    sync_requested = Signal()                            # a Refresh button was pressed
    projects_requested = Signal()                        # the card of Project Stage Aging, which has a page of its own

    def __init__(self, tokens: Tokens, api: ApiClient | None = None, runner: TaskRunner | None = None, parent: QWidget | None = None,
                 *, username: str = "", projects: ProjectFeed | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self._api, self._runner, self._projects = api, runner, projects
        self.setObjectName("cards_dashboard")
        self.loaded = False
        self._generation = 0
        self._waiting = 0                                # requests of the current round that have not answered yet
        self._keys: set[str] = set()                     # what the current round was started for
        self._beat = self._round_beat = 0                # sync answers so far; how many there were when the round started
        self._complete = False                           # everything on the cards comes from one complete reading
        self._from_lists = False                         # ... that asked the nine lists one by one, because the overview could not be read
        self._read_versions: tuple | None = None         # of the stored data at that reading (None: not known)
        self._good_until: str | None = None              # that reading is known to hold up to this moment
        self._whole = False                              # the running round asks all nine lists
        self._read_lists: dict[str, str | None] = {}     # the lists that answered in the latest round of that kind, with their times
        self._status_at_start: SyncStatus | None = None  # the sync status when the running round began
        self._closed = False                             # the window is going away; late answers no longer matter
        self._broken: set[str] = set()                   # cards whose last request failed
        self._quiet = False                              # the running round is a background refresh
        self._missed: set[str] = set()                   # cards with newer data that could not be read yet
        self._counted_at = 0.0
        self._as_of: dict[str, str | None] = {}
        self._sync_status: SyncStatus | None = None
        self._sync_asked = False                         # the service has answered, or failed to answer, at least once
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
        col.setSpacing(20)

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
        self.date_label = self._plain("", "home_date")
        self.date_line = QWidget()
        line = QHBoxLayout(self.date_line)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(8)
        line.addWidget(_IconLabel("calendar", "text_muted", 16, tokens), 0)
        line.addWidget(self.date_label, 1)
        facts.addWidget(self.date_line)
        facts.addStretch(1)
        self.refresh_button = RefreshButton(tokens, "Refresh dashboard counts")
        self.refresh_button.clicked.connect(self._refresh_clicked)
        head.addLayout(words, 1)
        head.addLayout(facts, 0)
        head.addSpacing(8)
        head.addWidget(self.refresh_button, 0, Qt.AlignVCenter)
        col.addLayout(head)
        self.freshness = FreshnessBar(tokens)

        self.nem_card = DashboardCard(tokens, "nem", NEM_TITLE, "truck", "coral", NEM_CAPTION, ("overdue", "Delayed"))
        self.backorder_card = DashboardCard(tokens, "backorder", BACKORDER_TITLE, "follow_up", "coral", BACKORDER_CAPTION, ("warning", "Past 48 h"))
        self.ready_card = DashboardCard(tokens, "ready", READY_TITLE, "inventory", "amber", READY_CAPTION, ("warning", "Past 48 h"))
        self.aging_card = DashboardCard(tokens, "aging", AGING_TITLE, "alert_shield", "rose", AGING_CAPTION, ("overdue", "Aging"))
        self.gr_card = DashboardCard(tokens, "gr", GR_TITLE, "receipt", "emerald", GR_CAPTION, ("warning", "Pending"))
        self.dropship_card = DashboardCard(tokens, "dropship", DROPSHIP_TITLE, "purchase", "amber", DROPSHIP_CAPTION, ("warning", "Past 24 h"))
        self.returns_card = DashboardCard(tokens, "returns", RETURNS_TITLE, "inventory", "emerald", RETURNS_CAPTION, ("warning", "Past 24 h"))
        self.rfq_card = DashboardCard(tokens, "rfq", RFQ_TITLE, "calendar", "coral", RFQ_CAPTION, ("warning", "Overdue"))
        self.job_work_card = DashboardCard(tokens, "jobwork", JOB_WORK_TITLE, "external", "amber", JOB_WORK_CAPTION, ("warning", "Past 72 h"))
        self.cards = (self.nem_card, self.backorder_card, self.ready_card, self.aging_card, self.gr_card, self.dropship_card, self.returns_card,
                      self.rfq_card, self.job_work_card)
        self.projects_card: DashboardCard | None = None          # not one of the nine lists: it has its own source and is in none of their totals
        if self._projects is not None:
            self.projects_card = DashboardCard(tokens, "projects", PROJECTS_TITLE, "project", "emerald", PROJECTS_CAPTION, ("info", "By stage"))
            self.projects_card.clicked.connect(lambda _=False: self.projects_requested.emit())
            self._projects.changed.connect(self._show_projects)
            self._projects.failed.connect(lambda _why: self._show_projects(self._projects.overview))
        self.status = self._plain("", "cards_status", True)
        self.status.hide()
        self.kpis = KpiStrip(tokens, {card.key: card.title_label.text() for card in self.cards})
        self.kpis.chosen.connect(lambda key, group: self.open_detail(key, group=group))
        self.grid = QGridLayout()
        self.grid.setSpacing(14)                         # as between the key figures
        for part in (self.freshness, self.status, self.kpis):
            col.addWidget(part)
        col.addLayout(self.grid)

        col.addStretch(1)
        self.home.setWidget(canvas)
        self.stack.addWidget(self.home)
        self._columns: int | None = None
        self._layout_cards(1000)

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
        self.rfq_detail = DetailPage(tokens, RFQ_TITLE, OverdueRfqsSection(tokens, api, runner), icon="calendar", accent="coral")
        self.job_work_detail = DetailPage(tokens, JOB_WORK_TITLE, JobWorkSection(tokens, api, runner), icon="external", accent="amber")
        self.details = {"nem": self.nem_detail, "backorder": self.backorder_detail, "ready": self.ready_detail, "aging": self.aging_detail, "gr": self.gr_detail,
                        "dropship": self.dropship_detail, "returns": self.returns_detail, "rfq": self.rfq_detail, "jobwork": self.job_work_detail}
        for page in self.details.values():
            self.detail_stack.addWidget(page)
            page.session_expired.connect(self.session_expired)
            page.section.refresh_button.clicked.connect(lambda _=False: self.sync_requested.emit())
        for card in self.cards:
            card.clicked.connect(lambda _=False, key=card.key: self.open_detail(key))

    #  layout 
    def _layout_cards(self, width: int) -> None:
        columns = next(n for start, n in COLUMNS_FROM if width >= start)
        if columns == self._columns:
            return
        self._columns = columns
        for i, card in enumerate((*self.cards, *([self.projects_card] if self.projects_card is not None else []))):
            self.grid.addWidget(card, i // columns, i % columns)
        for c in range(COLUMNS_FROM[0][1]):
            self.grid.setColumnStretch(c, 1 if c < columns else 0)
        # Nine cards take three rows with four columns and with three: the height stays the same, so Qt would keep the old places.
        QTimer.singleShot(0, self.grid, self._settle_cards)

    def _settle_cards(self) -> None:
        self.grid.invalidate()
        self.grid.activate()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        w = self.width()
        self._layout_cards(w)
        self.kpis.fit(w)

    #  navigation 
    @property
    def current_view(self) -> str:
        if self.stack.currentIndex() == 0:
            return "home"
        return next(key for key, page in self.details.items() if page is self.detail_stack.currentWidget())

    def open_detail(self, key: str, *, group: str = ANY) -> None:
        """The full list; or, asked by a key figure, one of its groups. That choice ends when the list is opened again."""
        page = self.details[key]
        if group != ANY:
            page.filters.preset(group)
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
        if not self.refresh_button.busy:                         # its answers are already on the way
            self.reload_counts()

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
        self.freshness.stop()
        self.refresh_button.finish(ok=False)
        for page in self.details.values():
            page.invalidate()

    def _refresh_clicked(self) -> None:
        if self.refresh_button.busy:                             # one refresh at a time; more clicks would only start the same reading again
            return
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
        self.kpis.show_loading()
        self._count({card.key for card in self.cards}, quiet=False)

    def refresh_areas(self, areas: Iterable[str]) -> None:
        areas = set(areas)
        self._refresh_quietly({key for key in self.details if AREA_OF.get(key, RECEIPTS) in areas})

    def catch_up(self) -> None:
        page = self.details.get(self.current_view)
        if self.loaded and time.monotonic() - self._counted_at > RECOUNT_AFTER:
            self._refresh_quietly(set(self.details))
        elif page is not None and page.section.outdated:
            page.section.refresh_quietly()
        self._missed |= self._broken                             # the service answers again: whatever failed before is read without waiting for a click
        if self._complete and self._waiting <= 0 and self._outdated():
            self._missed.add(OVERVIEW)
        self._count_missed()

    def _refresh_quietly(self, keys: set[str]) -> None:
        if not self.connected or not self.loaded:
            return
        for key in keys:
            section = self.details[key].section
            section.refresh_quietly() if key == self.current_view else section.mark_outdated()
        if self._waiting <= 0 or self._round_beat < self._beat:          # otherwise the running round already reads what the last sync answer announced
            self._missed |= keys
            self._count_missed()

    def _count_missed(self) -> None:
        if self._missed and self._waiting <= 0 and self.connected:
            keys, self._missed = self._missed, set()
            self._count(keys, quiet=True)

    #  one round: the overview answers for everything; only when it cannot be read, the lists are asked one by one, so that one of them does not hide the others
    def _count(self, keys: set[str], quiet: bool) -> None:
        self._generation += 1
        generation = self._generation
        self._keys, self._quiet, self._waiting, self._round_beat, self._counted_at = keys, quiet, 1, self._beat, time.monotonic()
        self._status_at_start, self._whole = self._sync_status, False
        self._runner.submit(self._api.get_overview, lambda data: self._overview_arrived(generation, data), lambda exc: self._overview_failed(generation, exc))
        self._show_sync()

    def _overview_arrived(self, generation: int, data: Overview) -> None:
        if generation != self._generation:
            return
        self._complete, self._from_lists, self._read_versions = True, False, data.versions
        times = [data.confirmed_at, *(x.as_of for x in data.lists if parse_utc(x.as_of) is not None)]
        self._good_until = None if parse_utc(data.confirmed_at) is None else min(times)          # never newer than the oldest list
        self._broken.clear()
        self.status.hide()
        self.kpis.show_overview(data)
        for card in self.cards:
            self._show_card(card, data.cards[card.key])
        self._answered()

    def _overview_failed(self, generation: int, exc: BaseException) -> None:
        if self._ended(exc) or generation != self._generation:
            return
        if self._quiet:                                          # the figures on screen stay; they are read again at the next occasion
            self._missed.add(OVERVIEW)
        else:
            self._broken.add(OVERVIEW)
            self._complete = self._from_lists = False
            self._read_versions = self._good_until = None
            self.kpis.show_failure()
        # a reading list by list is only worth something as a whole: it is repeated as a whole while it is incomplete, and when the stored data has changed
        self._whole = not self._complete or (self._from_lists and self._outdated())
        cards = [card for card in self.cards if self._whole or card.key in self._keys]
        self._waiting += len(cards)
        if self._whole:
            self._read_lists = {}
        if isinstance(exc, (ConnectionFailed, PermissionDenied)):        # nine more requests would get the same answer
            for card in cards:
                self._failed(generation, card, exc)
        else:
            self._ask_lists(generation, cards)
        self._answered()

    def _ask_lists(self, generation: int, cards: list[DashboardCard]) -> None:
        fetch = {"nem": self._api.list_nem_delays, "backorder": self._api.list_backorders, "ready": self._api.list_incoming_qc_ready, "aging": self._api.list_incoming_qc_aging,
                 "gr": self._api.list_gr_pending, "dropship": self._api.list_dropship_delayed, "returns": self._api.list_material_returns,
                 "rfq": self._api.list_overdue_rfqs, "jobwork": self._api.list_job_work}
        for card in cards:
            self._runner.submit(lambda ask=fetch[card.key]: ask(page=1, page_size=1), lambda data, card=card: self._counted(generation, card, data),
                                lambda exc, card=card: self._failed(generation, card, exc))

    def _counted(self, generation: int, card: DashboardCard, data) -> None:
        if generation != self._generation:
            return
        self._show_card(card, data)
        if self._whole:
            self._read_lists[card.key] = data.as_of
        self._broken.discard(card.key)
        if not self._broken - {OVERVIEW}:
            self.status.hide()
        self._answered()

    def _show_card(self, card: DashboardCard, data) -> None:             # CardFigures, or the answer of the card's own list
        if data.as_of is None and not data.total and card in (self.nem_card, self.ready_card, self.gr_card):
            card.set_never_read("Run the receipt sync")
        elif card is self.ready_card:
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
        elif card is self.rfq_card:
            self._count_rfqs(data)
        elif card is self.job_work_card:
            self._count_job_work(data)
        elif card is self.backorder_card:
            undated = data.unavailable_total
            card.set_count(data.total, f"48 h or more · {undated:,} date unavailable" if undated else BACKORDER_CAPTION)
            if undated and not data.total:
                card.chip.hide()                                # receipts without a date are not "all clear"
        else:
            card.set_count(data.total, None)
        card.fit_figures()
        self._as_of[card.key] = data.as_of
        partial = ((card is self.returns_card and data.problem is not None) or (card is self.rfq_card and not data.synced)
                   or (card is self.job_work_card and data.figures.problem is not None))         # a bare number in the sidebar would look final
        self.count_changed.emit(card.key, None if partial else card.count)

    def _show_projects(self, data) -> None:              # ProjectOverview, or None when it could not be read
        card = self.projects_card
        if data is None:
            card.set_count(None, "Could not be read. The dashboard tries again by itself.")
        elif not data.projects:
            card.set_never_read(data.status.note or PROJECTS_CAPTION)
        else:
            oldest = f" · longest {data.oldest_seconds // 86_400:,} d" if data.oldest_seconds is not None else ""
            undated = f"{data.undated:,} without a date" if data.undated else PROJECTS_CAPTION
            card.set_count(data.pending, f"{plural(data.projects, 'project', 'projects')}{oldest}\n{undated}")
            card.unit_label.setText("task" if data.pending == 1 else "tasks")
            card.setAccessibleDescription(f"{data.pending} pending tasks")
            card.fit_figures()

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
        card, state = self.returns_card, {None: None, RETURNS_NOT_SYNCED: LINKS_NOT_SYNCED}.get(data.problem, RETURNS_NOT_CONFIRMED)
        card.set_count(data.total if state is None else data.total or None,
                       f"NEI {words(data.nei_total, data.nei_check)} · NEM {words(data.nem_total, data.nem_check)}{unreadable}")
        if state is not None:                                    # a count that may not be complete must not look final or "all clear"
            card.chip.setVisible(True)
            card.chip.set_state("info", state)
        elif data.unreadable and not data.total:
            card.chip.hide()                                     # an order that cannot be judged is not the same as "all clear"

    def _count_rfqs(self, data) -> None:
        card, f = self.rfq_card, data.figures
        if not data.synced and not data.total:
            card.set_never_read(RFQ_FIRST_READ)
            return
        other = f" · other {f.other:,}" if f.other else ""
        undated = f" · {f.undated:,} without date" if f.undated else ""
        card.set_count(data.total, f"RFQ {f.draft:,} · RFQ Sent {f.sent:,}{undated}\nNEI {f.nei:,} · NEM {f.nem:,}{other} · oldest {f.oldest_seconds // 86_400:,} d"
                       if f.oldest_seconds is not None else RFQ_CAPTION + undated)
        if not data.synced:                                      # the first read stopped half way: the count is not complete
            card.chip.setVisible(True)
            card.chip.set_state("info", LINKS_NOT_SYNCED)
        elif f.undated and not data.total:
            card.chip.hide()                                     # an RFQ that cannot be judged is not the same as "all clear"

    def _count_job_work(self, data) -> None:
        card, f = self.job_work_card, data.figures
        if f.nem_check == f.nei_check == RETURNS_NOT_SYNCED and not data.total and not f.unavailable:
            card.set_never_read(JOB_WORK_FIRST_READ)
            return
        of = lambda total, check: (f"{total:,}" if check == RETURNS_OK else f"{total:,} so far" if total else "not synced yet" if check == RETURNS_NOT_SYNCED else "check type")
        oldest = f" · oldest {f.oldest_seconds // 86_400:,} d" if f.oldest_seconds is not None else ""
        card.set_count(data.total if f.problem is None else data.total or None,
                       f"NEM {of(f.nem, f.nem_check)} · NEI {of(f.nei, f.nei_check)}{oldest}\n" + (f"72 h or more · {f.unavailable:,} date unavailable" if f.unavailable else JOB_WORK_CAPTION))
        if f.problem is not None:                                # a count that may not be complete must not look final or "all clear"
            card.chip.setVisible(True)
            card.chip.set_state("info", LINKS_NOT_SYNCED if f.problem == RETURNS_NOT_SYNCED else RETURNS_NOT_CONFIRMED)
        elif f.unavailable and not data.total:
            card.chip.hide()                                     # transfers without a date are not "all clear"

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
        card.set_count(None, {"returns": RETURNS_CAPTION, "rfq": RFQ_CAPTION, "jobwork": JOB_WORK_CAPTION}.get(card.key))      # no other counts next to a dash
        self.count_changed.emit(card.key, None)
        self.status.setText("Error: " + (exc.message if isinstance(exc, ApiError) else "Something went wrong.")
                            + " The affected card shows a dash. Use Refresh to try again; the dashboard also tries again by itself.")
        self.status.show()
        self._answered()

    def _answered(self) -> None:
        self._waiting -= 1
        if self._waiting <= 0 and self._whole and not self._unread():        # all nine lists answered in this one round: that is a complete reading as well
            self._complete, self._from_lists, self._good_until = True, True, min(self._read_lists.values())
            self._read_versions = self._status_at_start.versions if self._status_at_start is not None else None
        if self._waiting <= 0 and not self._broken and not self._missed:
            self.freshness.show_refreshed(utc_now())
        if self._waiting <= 0:
            again = self._complete and self._round_beat < self._beat and self._outdated()     # a sync answer overtook this round
            if again:
                self._missed.add(OVERVIEW)
            if not self._quiet:
                self.refresh_button.finish(ok=not self._broken)
            if again or not self._quiet:
                self._count_missed()
        self._show_sync()

    #  date and synchronisation 
    def _show_date(self) -> None:
        self.date_label.setText(long_date(date.today()))

    def show_sync(self, status: SyncStatus | None) -> None:
        """What the service reports about the sync. The time also moves on when a sync found nothing new and nothing had to be read again."""
        self._sync_status, self._sync_asked = status, True
        self._beat += status is not None
        self._show_sync()

    def _outdated(self) -> bool:                                 # the service has stored something since the figures on screen were read, or may have
        return self._sync_status is not None and self._complete and self._read_versions != self._sync_status.versions

    def _unread(self) -> tuple[DashboardCard, ...]:              # the cards whose list did not answer with a time in the latest round
        return tuple(card for card in self.cards if parse_utc(self._read_lists.get(card.key)) is None)

    def _show_sync(self) -> None:
        """The time belongs to the figures on screen. A newer sync only counts for them while the stored data is still what they were read from."""
        status, reported = self._sync_status, self._sync_status.last_success if self._sync_status is not None else None
        asked, missing = self._sync_asked, ()
        if self._complete:
            if status is not None and not self._outdated():
                self._good_until = max((t for t in (self._good_until, reported) if parse_utc(t) is not None), default=None)      # one fixed format: text order is time order
            last = self._good_until
        elif not self.loaded:
            last = reported                                              # nothing was asked for yet
        elif self._waiting > 0:
            status, last, asked = None, reported, False                  # the first figures, or the lists one by one, are still on their way
        else:
            last, missing = None, tuple(MODULES[card.key] for card in self._unread())
        if status is not None and parse_utc(reported) is None:
            last = reported                                              # never complete, or not readable: no other time may stand in for it
        self.freshness.show_status(status, last, asked=asked, any_read=any(parse_utc(t) is not None for t in self._as_of.values()),
                                   behind=self._outdated() and self._waiting <= 0, missing=missing)
        times = [f"{card.title_label.text()}: {(stamp_ist(self._as_of[card.key]) or 'never synchronised') if card.key in self._as_of else 'not read'}" for card in self.cards]
        self.freshness.setToolTip("\n".join([*(times if self._as_of or self._complete or missing else ()), limits().words()]))

    def _restyle(self) -> None:
        t = self.tokens
        self.home.setStyleSheet(f"QScrollArea#cards_home {{ background: {t['bg']}; border: none; }} "
                                f"QWidget#cards_canvas, QWidget#cards_content {{ background: {t['bg']}; }}")
        self.detail_host.setStyleSheet(
            f"QWidget#detail_host {{ background: {t['bg']}; }} "
            f"QPushButton#back_button {{ background: transparent; color: {t['accent']}; border: {t['border_width']}px solid transparent; padding: 0 {t['space_2']}px; }} "
            f"QPushButton#back_button:hover {{ background: {t['accent_soft']}; }} "
            f"QPushButton#back_button:focus {{ border: {t['focus_width']}px solid {t['focus']}; }}")
        css = lambda role, size, weight="weight_regular": f"color: {t[role]}; font-size: {t[size]}pt; font-weight: {t[weight]}; background: transparent;"
        self.welcome_label.setStyleSheet(css("text_secondary", "font_body", "weight_medium"))
        for label in (self.note_label, self.trail):
            label.setStyleSheet(css("text_muted", "font_body" if label is self.note_label else "font_caption"))
        self.date_label.setStyleSheet(css("text_secondary", "font_body"))
        self.status.setStyleSheet(f"color: {t['overdue']}; background: {t['overdue_soft']}; border: {t['border_width']}px solid {t['overdue_border']}; "
                                  f"border-radius: {t['radius_md']}px; padding: 8px 12px; font-size: {t['font_body']}pt;")
