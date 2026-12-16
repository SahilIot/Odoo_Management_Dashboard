"""Purchase Intelligence, Stage 7A: ONE vertically scrollable page (header, status strip, five KPI cards, reserved sections).

It replaces the five-tab ``PurchaseWorkspace`` in the main window; that class is left intact so the change can be rolled back by
restoring one line in ``main_window.py``. Data comes only from two existing read-only endpoints through the existing API client and
TaskRunner (the GUI thread never waits for the network): ``/purchases/intelligence/overview`` and ``/purchases/sync-status``.
Counts are the backend's values, never recalculated here.

Honesty rules: the environment is shown as a configured label only (not independently verified); the cache does not record which
server or database it came from, so no URL or database name is shown; "Expected date passed" does not say goods are missing.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.ui.pages import plain_label
from desktop.ui.purchase_intelligence import LATE_HEADING, business_time, meta_lines
from desktop.workers import TaskRunner

PAGE_TITLE = "Purchase Intelligence"
ENVIRONMENT_LABEL = "Environment label: TEST (configured, not independently verified)."
SUBTITLE = "Cached from the last synchronisation, not a live Odoo query."
LATER_STAGE_NOTE = "Available in a later stage (7B / 7C)."

SECTION_TITLES = {"attention": "Purchase attention required", "suppliers": "Supplier analysis", "follow_up": "Follow-up",
                  "orders": "All purchase orders"}
KPI_TITLES = (("total", "Total purchase orders"), ("open", "Open purchase orders"), ("passed", LATE_HEADING),
              ("missing_date", "Missing expected delivery date"), ("unassigned", "Orders without assigned buyer"))

# colours: green = success, amber = running / partial / never synced, red = failed / interrupted
GREEN, AMBER, RED, GREY = "#1b7a3a", "#b26a00", "#b00020", "#555555"
SYNC_LOOK = {"success": ("Success", GREEN), "running": ("Running", AMBER), "partial": ("Partial", AMBER),
             "never_synced": ("Never synced", AMBER), "failed": ("Failed", RED), "interrupted": ("Interrupted", RED)}


def age_text(seconds: int) -> str:
    return f"{seconds} s" if seconds < 120 else f"{seconds // 60} min"


def chip(name: str, caption: str) -> tuple[QFrame, object]:
    """A compact status chip: small caption above a bold value. Returns (frame, value label)."""
    frame = QFrame()
    frame.setObjectName(f"chip_{name}")
    frame.setFrameShape(QFrame.StyledPanel)
    inner = QVBoxLayout(frame)
    inner.setContentsMargins(10, 6, 10, 6)
    inner.setSpacing(2)
    cap = plain_label(caption, object_name=f"chip_{name}_caption")
    cap.setStyleSheet("color: #555555; font-size: 11px;")
    value = plain_label("-", object_name=f"chip_{name}_value")
    value.setStyleSheet("font-weight: bold;")
    inner.addWidget(cap)
    inner.addWidget(value)
    return frame, value


def colour(label, hex_colour: str) -> None:
    label.setStyleSheet(f"font-weight: bold; color: {hex_colour};")


class PurchaseIntelligencePage(QScrollArea):
    """The single-page Purchase Intelligence view. Loads once when first shown; Refresh reloads both requests."""

    session_expired = Signal()

    def __init__(self, api: ApiClient, runner: TaskRunner, parent: QWidget | None = None):
        super().__init__(parent)
        self._api, self._runner = api, runner
        self.loaded = False                    # the overview has been rendered at least once
        self.loading = False
        self.requests_started = 0              # loads started (each = one overview + one sync-status request)
        self._generation = 0                   # an older response never overwrites the data of a newer load
        self._pending = 0
        self._overview_ok = False
        self.setObjectName("purchase_intelligence_page")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        body.setObjectName("purchase_intelligence_body")
        layout = QVBoxLayout(body)
        layout.setContentsMargins(16, 12, 16, 16)
        layout.setSpacing(12)
        layout.addLayout(self._build_header())
        layout.addWidget(self._build_status_strip())
        layout.addLayout(self._build_kpis())
        layout.addLayout(self._build_sections(), 1)
        self.setWidget(body)
        self._reset_values()

    # ---- construction ------------------------------------------------------------------------------------------------------
    def _build_header(self) -> QHBoxLayout:
        row = QHBoxLayout()
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.title_label = plain_label(PAGE_TITLE, object_name="page_title", bold=True)
        self.environment_label = plain_label(ENVIRONMENT_LABEL, object_name="environment_label")
        self.environment_label.setStyleSheet(f"color: {AMBER}; font-weight: bold;")
        self.subtitle_label = plain_label(SUBTITLE, object_name="page_subtitle")
        self.subtitle_label.setStyleSheet("color: #555555;")
        for w in (self.title_label, self.environment_label, self.subtitle_label):
            texts.addWidget(w)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setObjectName("refresh_button")
        self.refresh_button.clicked.connect(self.refresh)
        row.addLayout(texts, 1)
        row.addWidget(self.refresh_button, 0, Qt.AlignTop)
        return row

    def _build_status_strip(self) -> QWidget:
        box = QWidget()
        box.setObjectName("status_strip")
        outer = QVBoxLayout(box)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)
        strip = QHBoxLayout()
        strip.setSpacing(8)
        self.chips = {}
        for key, caption in (("sync", "Latest synchronisation"), ("last_success", "Last successful sync (IST)"),
                             ("cache_age", "Cache age"), ("orders", "Cached purchase orders"),
                             ("records_seen", "Records seen by last successful sync"), ("completeness", "Completeness")):
            frame, value = chip(key, caption)
            strip.addWidget(frame, 1)
            self.chips[key] = value
        self.warning = plain_label("", object_name="warning_line", bold=False)
        self.warning.setStyleSheet(f"color: {RED}; font-weight: bold;")
        self.warning.hide()
        self.status = plain_label("", object_name="status")
        self.progress = QProgressBar()
        self.progress.setObjectName("progress")
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setMaximumHeight(6)
        self.progress.hide()
        outer.addLayout(strip)
        for w in (self.warning, self.status, self.progress):
            outer.addWidget(w)
        return box

    def _build_kpis(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.cards: dict[str, tuple] = {}
        for key, title in KPI_TITLES:
            frame = QFrame()                     # a plain frame: the cards are deliberately not clickable in Stage 7A
            frame.setObjectName(f"kpi_{key}")
            frame.setFrameShape(QFrame.StyledPanel)
            frame.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
            inner = QVBoxLayout(frame)
            inner.setContentsMargins(10, 8, 10, 8)
            inner.setSpacing(2)
            heading = plain_label(title, object_name=f"kpi_{key}_title")
            heading.setStyleSheet("color: #555555; font-size: 11px;")
            value = plain_label("-", object_name=f"kpi_{key}_value", bold=True)
            sub = plain_label("", object_name=f"kpi_{key}_sub")
            sub.setStyleSheet("color: #555555; font-size: 11px;")
            for w in (heading, value, sub):
                inner.addWidget(w)
            inner.addStretch(1)
            row.addWidget(frame, 1)
            self.cards[key] = (value, sub)
        return row

    def _reserved(self, key: str) -> QFrame:
        frame = QFrame()
        frame.setObjectName(f"section_{key}")
        frame.setFrameShape(QFrame.StyledPanel)
        inner = QVBoxLayout(frame)
        inner.setContentsMargins(12, 8, 12, 8)
        inner.setSpacing(4)
        inner.addWidget(plain_label(SECTION_TITLES[key], object_name=f"section_{key}_title", bold=True))
        note = plain_label(LATER_STAGE_NOTE, object_name=f"section_{key}_note")
        note.setStyleSheet("color: #555555;")
        inner.addWidget(note)
        inner.addStretch(1)
        frame.setMinimumHeight(80)
        return frame

    def _build_sections(self) -> QVBoxLayout:
        column = QVBoxLayout()
        column.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(12)
        self.sections = {key: self._reserved(key) for key in SECTION_TITLES}
        top.addWidget(self.sections["attention"], 1)
        top.addWidget(self.sections["suppliers"], 1)
        column.addLayout(top)
        column.addWidget(self.sections["follow_up"])
        column.addWidget(self.sections["orders"])
        column.addStretch(1)
        return column

    # ---- loading ------------------------------------------------------------------------------------------------------------
    def ensure_loaded(self) -> None:
        """Called by the main window whenever the page is shown: only the first call loads."""
        if not self.loaded and not self.loading and self.requests_started == 0:
            self.reload()

    def refresh(self) -> None:
        self.reload()

    def invalidate(self) -> None:
        self._generation += 1
        self.loading = False

    def reload(self) -> None:
        self._generation += 1
        generation = self._generation
        self.loading = True
        self.requests_started += 1
        self._pending = 2
        self._overview_ok = False
        self._status = None
        self._sync_unavailable = False
        self.progress.show()
        self.refresh_button.setEnabled(False)
        self.status.setText("Loading...")
        self._runner.submit(self._api.get_intelligence_overview, lambda data: self._overview(generation, data),
                            lambda exc: self._overview_failed(generation, exc))
        self._runner.submit(self._api.get_purchase_sync_status, lambda data: self._sync(generation, data),
                            lambda exc: self._sync_failed(generation, exc))

    def _settle(self) -> None:
        self._pending -= 1
        if self._pending <= 0:
            self.loading = False
            self.progress.hide()
            self.refresh_button.setEnabled(True)

    # ---- overview ----------------------------------------------------------------------------------------------------------
    def _overview(self, generation: int, o) -> None:
        if generation != self._generation:
            return
        self._settle()
        self.loaded = True
        self._overview_ok = True
        self._o = o
        self._render_overview(o)
        self._update_status_text()

    def _overview_failed(self, generation: int, exc: BaseException) -> None:
        if generation != self._generation:
            return
        self._settle()
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
            return
        self._reset_overview()                                  # no old figures are left on screen as if they were current
        self.error_text = "Error: " + (exc.message if isinstance(exc, ApiError) else "Something went wrong. Please try again.")
        self.status.setText(self.error_text + "  Use Refresh to try again.")

    def _sync(self, generation: int, s) -> None:
        if generation != self._generation:
            return
        self._settle()
        self._status = s
        self._render_sync(s)
        self._update_status_text()

    def _sync_failed(self, generation: int, exc: BaseException) -> None:
        if generation != self._generation:
            return
        self._settle()
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
            return
        self._status = None
        self._sync_unavailable = True
        self._reset_sync()
        for key in ("sync", "last_success", "records_seen"):
            self.chips[key].setText("Unavailable")
            colour(self.chips[key], GREY)
        self._update_status_text()

    def _update_status_text(self) -> None:
        if self._pending > 0:
            return                                              # still loading: keep the loading text
        if self._overview_ok:
            self.status.setText("Status information could not be loaded. Use Refresh to try again." if self._sync_unavailable else "")

    # ---- rendering ---------------------------------------------------------------------------------------------------------
    def _render_overview(self, o) -> None:
        c = self.cards
        c["total"][0].setText(f"{o.total:,}")
        c["total"][1].setText("Calculated from cached orders")
        c["open"][0].setText(f"{o.open:,}")
        c["open"][1].setText(f"of which confirmed: {o.open_confirmed:,}")
        c["passed"][0].setText(f"{o.passed_count:,}")
        c["passed"][1].setText(f"largest: {o.passed_max_days} day(s)")
        c["missing_date"][0].setText(f"{o.missing_all:,}")
        c["missing_date"][1].setText(f"open orders: {o.missing_open:,}")
        c["unassigned"][0].setText(f"{o.unassigned_all:,}")
        c["unassigned"][1].setText(f"open orders: {o.unassigned_open:,}")
        meta = o.meta
        self.chips["orders"].setText(f"{o.total:,}")
        self.chips["cache_age"].setText(age_text(meta.age_seconds) + f" ({meta.cache_state})")
        if meta.truncated or not meta.complete:
            limit = f" at {meta.record_limit:,}" if meta.truncated and meta.record_limit else ""
            self.chips["completeness"].setText("Incomplete / truncated" + limit)
            colour(self.chips["completeness"], RED)
        else:
            self.chips["completeness"].setText("Complete")
            colour(self.chips["completeness"], GREEN)
        warning = meta_lines(meta)[1]
        if meta.stale and not warning:
            warning = "The shown result is an earlier cached result (stale)."
        self.warning.setText(warning)
        self.warning.setVisible(bool(warning))
        if self._status is None and not self._sync_unavailable:
            state = SYNC_LOOK.get(meta.sync_state)                # until the status endpoint answers, the state the overview reports
            if state:
                self.chips["sync"].setText(state[0])
                colour(self.chips["sync"], state[1])

    def _render_sync(self, s) -> None:
        label, hue = SYNC_LOOK[s.state]
        self.chips["sync"].setText(label)
        colour(self.chips["sync"], hue)
        if s.last_success is None:
            self.chips["last_success"].setText("Never")
            self.chips["records_seen"].setText("-")
        else:
            self.chips["last_success"].setText(business_time(s.last_success.finished_at or s.last_success.started_at))
            self.chips["records_seen"].setText(f"{s.last_success.records_seen:,}")

    def _reset_sync(self) -> None:
        for key in ("sync", "last_success", "records_seen"):
            self.chips[key].setText("-")
            self.chips[key].setStyleSheet("font-weight: bold;")

    def _reset_overview(self) -> None:
        self._o = None
        for value, sub in self.cards.values():
            value.setText("-")
            sub.setText("")
        for key in ("cache_age", "orders", "completeness"):
            self.chips[key].setText("-")
            self.chips[key].setStyleSheet("font-weight: bold;")
        self.warning.hide()
        self.warning.setText("")

    def _reset_values(self) -> None:
        self._o = None
        self._status = None
        self._sync_unavailable = False
        self.error_text = ""
        self._reset_overview()
        self._reset_sync()
