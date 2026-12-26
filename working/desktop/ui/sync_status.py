# Keeps the service informed that the application is open, and shows the state of the shared Odoo sync in the header.
from __future__ import annotations
from datetime import datetime, timezone
from typing import Mapping
from PySide6.QtCore import QObject, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import QPushButton, QSizePolicy, QToolTip, QWidget
from desktop.api import sync_models as sm
from desktop.api.client import ApiClient
from desktop.api.errors import SessionExpired
from desktop.ui.formatting import IST, MONTHS, parse_utc, stamp_ist
from desktop.ui.icons import themed_icon
from desktop.ui.widgets import Themed
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]
BEAT_MS = 30_000                                         # the service counts an application as closed after 120 s of silence
BUSY_BEAT_MS = 5_000                                     # while a sync is running or was just requested
BUSY_BEATS_AFTER_REQUEST = 12

class SyncMonitor(QObject):
    changed = Signal(object, str)                        # SyncStatus (None: the service did not answer), answer to the last request
    areas_changed = Signal(object)                       # set of areas whose stored data may have changed
    session_expired = Signal()

    def __init__(self, api: ApiClient, runner: TaskRunner, parent: QObject | None = None):
        super().__init__(parent)
        self._api, self._runner = api, runner
        self.status: sm.SyncStatus | None = None
        self.answer = ""
        self._versions: dict[str, int] | None = None
        self._running = self._asking = self._stopped = False
        self._busy_beats = 0
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)                  # the next beat is planned only after the answer, so beats never overlap
        self._timer.timeout.connect(self.beat)

    def start(self) -> None:
        self.beat()

    def stop(self) -> None:
        self._stopped = True
        self._timer.stop()

    def beat(self) -> None:
        if self._running or self._stopped:
            return
        self._running = True
        self._timer.stop()
        self._runner.submit(self._api.heartbeat, self._arrived, self._failed)

    def request(self) -> None:
        if self._asking or self._stopped:
            return
        self._asking = True
        self._runner.submit(self._api.request_sync, self._answered, self._refused)

    def _answered(self, result: tuple[str, sm.SyncStatus]) -> None:
        self._asking = False
        if self._stopped:
            return
        self.answer, status = result
        self._busy_beats = BUSY_BEATS_AFTER_REQUEST if self.answer in (sm.REQUESTED, sm.RUNNING) else 0
        self._take(status)

    def _refused(self, exc: BaseException) -> None:
        self._asking = False
        self._lost(exc)

    def _arrived(self, status: sm.SyncStatus) -> None:
        self._running = False
        if self._stopped:
            return
        self._busy_beats = max(0, self._busy_beats - 1)
        if not self._busy_beats:
            self.answer = ""
        self._take(status)

    def _failed(self, exc: BaseException) -> None:
        self._running = False
        self._lost(exc)

    def _lost(self, exc: BaseException) -> None:
        if self._stopped:
            return
        if isinstance(exc, SessionExpired):
            self.stop()
            self.session_expired.emit()
            return
        self.status, self.answer = None, ""
        self._plan()
        self.changed.emit(None, "")

    def _take(self, status: sm.SyncStatus) -> None:
        self.status = status
        versions, before = dict(status.versions), self._versions
        self._versions = versions
        self._plan()
        self.changed.emit(status, self.answer)
        areas = set() if before is None else {a for a in versions if versions[a] != before.get(a)}
        if areas:
            self.areas_changed.emit(areas)

    def _plan(self) -> None:
        if not self._running and not self._stopped:
            busy = self._busy_beats > 0 or (self.status is not None and self.status.state == sm.SYNCING)
            self._timer.start(BUSY_BEAT_MS if busy else BEAT_MS)

# state -> (words, colour role, icon)
LOOKS = {sm.NOT_SYNCED: ("Not synced", "neutral", "info"), sm.SYNCING: ("Syncing", "info", "refresh"), sm.SYNCED: ("Synced", "normal", "success"),
         sm.FAILED: ("Sync failed", "overdue", "warning"), sm.PARTIAL: ("Partly synced", "warning", "warning"), sm.STALE: ("Out of date", "warning", "warning")}
UNKNOWN = ("Status unknown", "neutral", "info")
ANSWERS = {sm.REQUESTED: "A new sync was requested.", sm.RUNNING: "A sync is already running; this one is shared by everybody.",
           sm.RECENT: "Odoo was read less than a minute ago, so no new sync was started.", sm.UNAVAILABLE: "Refresh showed the stored data again; no Odoo sync was started."}
AREA_NAMES = {sm.RECEIPTS: "receipts", sm.QUALITY: "quality alerts"}

def short_time(iso_utc: str | None, now: datetime | None = None) -> str:
    moment = parse_utc(iso_utc)
    if moment is None:
        return ""
    moment, today = moment + IST, (now or datetime.now(timezone.utc).replace(tzinfo=None)) + IST
    return f"{moment:%H:%M}" if moment.date() == today.date() else f"{moment.day} {MONTHS[moment.month - 1]}"

def label_text(status: sm.SyncStatus | None, now: datetime | None = None) -> str:
    if status is None:
        return UNKNOWN[0]
    words = LOOKS[status.state][0]
    if status.state == sm.SYNCING:
        return f"{words} {min(99, status.seen * 100 // status.expected)}%" if status.expected and status.seen else f"{words}…"
    when = short_time(status.last_success, now) if status.state in (sm.SYNCED, sm.STALE) else ""
    return f"{words} {when}" if when else words

def details(status: sm.SyncStatus | None, answer: str = "") -> str:
    if status is None:
        return "The service did not answer. The records on screen are the last ones that were read."
    lines = [ANSWERS[answer]] if answer in ANSWERS else []
    if status.state == sm.SYNCING:
        of = f" of about {status.expected:,}" if status.expected else ""
        lines.append(f"Reading {AREA_NAMES.get(status.running, 'records')}: {status.seen:,}{of} records so far")
    lines.append(f"Last successful sync: {stamp_ist(status.last_success) or 'never'}")
    if status.next_at:
        lines.append(f"Next check: {stamp_ist(status.next_at) or 'not known'}")
    if status.state != sm.SYNCING and status.last_success:
        lines.append(f"Last sync: {status.inserted:,} new and {status.updated:,} changed records")
    if status.error:
        lines.append(f"Latest problem: {status.error}")
    if status.stale and status.state != sm.STALE:
        lines.append("The records may be out of date.")
    if status.note:
        lines.append(status.note)
    return "\n".join(lines)

class SyncIndicator(QPushButton, Themed):
    def __init__(self, tokens: Tokens, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("sync_indicator")
        self.setCursor(Qt.PointingHandCursor)
        self.setIconSize(QSize(14, 14))
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self._look = UNKNOWN
        self.setText("Checking…")
        self.setAccessibleName("Odoo sync")
        self.clicked.connect(lambda: QToolTip.showText(self.mapToGlobal(QPoint(0, self.height())), self.toolTip(), self))
        self._restyle()

    def show_status(self, status: sm.SyncStatus | None, answer: str = "") -> None:
        look = UNKNOWN if status is None else LOOKS[status.state]
        self.setText(label_text(status))
        self.setToolTip(details(status, answer))
        self.setAccessibleName(f"Odoo sync: {self.text()}")
        self.setAccessibleDescription(self.toolTip())
        if look != self._look:
            self._look = look
            self._restyle()

    @property
    def role(self) -> str:
        return self._look[1]

    def _restyle(self) -> None:
        t, (_, role, icon) = self.tokens, self._look
        self.setIcon(themed_icon(icon, t, role, 14))
        self.setStyleSheet(f"QPushButton#sync_indicator {{ background: {t[role + '_soft']}; color: {t[role]}; border: {t['border_width']}px solid {t[role + '_border']}; "
                           f"border-radius: 14px; padding: 0 {t['space_2']}px; min-height: 26px; max-height: 26px; font-size: {t['font_caption']}pt; "
                           f"font-weight: {t['weight_semibold']}; }} "
                           f"QPushButton#sync_indicator:focus {{ border: {t['focus_width']}px solid {t['focus']}; }}")
