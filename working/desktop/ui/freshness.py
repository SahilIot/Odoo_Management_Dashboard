# How old the data on screen is. Everything comes from the sync times that the service has stored; nothing is measured from the start of this
# application, and nothing here asks the source system for anything.
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Mapping
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget
from desktop.api import sync_models as sm
from desktop.ui.components import IconTile
from desktop.ui.formatting import IST, parse_utc, stamp_ist
from desktop.ui.sync_status import AREA_NAMES, ago
from desktop.ui.widgets import StatusChip, Themed

Tokens = Mapping[str, object]
CHECKING, FRESH, OLD, BEHIND, STALE, INCOMPLETE = "checking", "fresh", "old", "behind", "stale", "incomplete"
NEVER, RUNNING, FAILED, PARTIAL, UNAVAILABLE = "never", "running", "failed", "partial", "unavailable"
# With automatic sync the service itself knows when the data is late. Without it, only the age can tell:
OLD_AFTER = timedelta(minutes=15)                        # as long as the dashboard waits before it reads its counts again
STALE_AFTER = timedelta(hours=24)                        # the shortest limit of the lists: data this old can miss a whole day of new records
MOST = timedelta(days=30)
CLOCK_TOLERANCE = timedelta(minutes=2)                   # a time further in the future cannot be a finished sync
NO_TIME = "Last sync unavailable"
CLOCK_MS = 5_000
# kind -> (words, colour role, icon)
LOOKS = {CHECKING: ("Checking the sync status…", "neutral", "refresh"), FRESH: ("Data is up to date", "normal", "success"),
         OLD: ("Data is getting old", "warning", "follow_up"), BEHIND: ("Newer data is not shown yet", "warning", "warning"),
         INCOMPLETE: ("Not all lists could be read", "warning", "warning"), STALE: ("Data is out of date", "overdue", "warning"),
         NEVER: ("Never synchronised", "warning", "info"), RUNNING: ("Sync is running", "info", "refresh"),
         FAILED: ("Last sync failed", "overdue", "warning"), PARTIAL: ("Last sync was incomplete", "warning", "warning"),
         UNAVAILABLE: ("Sync status unavailable", "neutral", "info")}
NOT_COMPLETE = "Not fully synchronised yet"
LISTS = 8
MISSING_WHY = "Not read: {names}. The dashboard tries again by itself."
NEW_DATA = "New data appears here as soon as it is stored."
BEHIND_WHY = "The latest figures could not be read. The dashboard tries again by itself."
UNREADABLE = "Sync time not readable"
AUTOMATIC = {True: ("normal", "Automatic sync on"), False: ("info", "Automatic sync off")}

@dataclass(frozen=True)
class Limits:
    old_after: timedelta = OLD_AFTER
    stale_after: timedelta = STALE_AFTER

    def __post_init__(self) -> None:
        if not timedelta(minutes=1) <= self.old_after < self.stale_after <= MOST:
            raise ValueError("The first limit must be at least 1 minute and below the second one, which may be 30 days at most.")

    def words(self) -> str:
        return f"Without automatic sync, data is getting old after {span(self.old_after)} and out of date after {span(self.stale_after)}."

_limits = Limits()

def use_limits(limits: Limits) -> None:                  # once, when the application starts
    global _limits
    _limits = limits

def limits() -> Limits:
    return _limits

def span(length: timedelta) -> str:                      # "15 minutes", "24 hours", "1 hour 30 minutes"
    hours, minutes = divmod(round(length.total_seconds() / 60), 60)
    return " ".join(f"{n} {unit}{'' if n == 1 else 's'}" for n, unit in ((hours, "hour"), (minutes, "minute")) if n)

@dataclass(frozen=True)
class Freshness:
    kind: str
    title: str
    when: str                                            # the last successful sync in IST with its age, or that there is none
    detail: str = ""                                     # why, when there is something to explain

    @property
    def role(self) -> str:
        return LOOKS[self.kind][1]

    @property
    def icon(self) -> str:
        return LOOKS[self.kind][2]

def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)

def usable(iso_utc: str | None, now: datetime) -> bool:
    moment = parse_utc(iso_utc)
    return moment is not None and moment - now <= CLOCK_TOLERANCE

def when_text(iso_utc: str | None, now: datetime, label: str = "Last successful sync") -> str:
    return f"{label}: {stamp_ist(iso_utc)}  ·  {ago(iso_utc, now)}" if usable(iso_utc, now) else NO_TIME

def progress_text(status: sm.SyncStatus) -> str:         # how far the running sync is, as far as that can be known
    area = AREA_NAMES.get(status.running, "records")
    if not status.seen:
        return f"Reading {area}…"
    if not status.expected:
        return f"Reading {area}: {status.seen:,} records so far."
    return f"Reading {area}: {status.seen:,} of about {status.expected:,} records ({min(99, status.seen * 100 // status.expected)}%)."

def next_text(status: sm.SyncStatus | None, now: datetime) -> str:
    due = parse_utc(status.next_at) if status is not None and status.automatic and status.state != sm.SYNCING else None
    if due is None:
        return ""
    what = "Next attempt" if status.state in (sm.FAILED, sm.PARTIAL) else "Next sync"
    return f"{what} {(due + IST):%H:%M} IST" if due > now else f"{what} is due now"

def judge(status: sm.SyncStatus | None, last_success: str | None, now: datetime, *, asked: bool = True, any_read: bool = False,
          behind: bool = False, missing: tuple[str, ...] = ()) -> Freshness:
    at = lambda kind, when, detail="", title=None: Freshness(kind, title or LOOKS[kind][0], when, detail)
    known = usable(last_success, now)
    if status is None:
        when = when_text(last_success, now, "Last known sync")
        return at(UNAVAILABLE, when, "The dashboard service did not answer. The figures below are the last ones that were read.") if asked else at(CHECKING, when)
    when, problem = when_text(last_success, now), status.error or ""
    if missing and status.last_success is not None:
        when, why = f"{LISTS - len(missing)} of {LISTS} lists were read", MISSING_WHY.format(names=", ".join(missing))
        kind = {sm.SYNCING: RUNNING, sm.FAILED: FAILED, sm.PARTIAL: PARTIAL}.get(status.state, INCOMPLETE)
        return at(kind, when, " ".join(x for x in (problem, why) if x))
    if status.state == sm.SYNCING:
        return at(RUNNING, when, " ".join(x for x in (progress_text(status), NEW_DATA, f"Latest problem: {problem}" if problem else "") if x))
    if status.state in (sm.FAILED, sm.PARTIAL):
        return at(FAILED if status.state == sm.FAILED else PARTIAL, when, " ".join(x for x in (problem, status.note) if x))
    if last_success is None and status.last_success is not None:
        return at(BEHIND, "The figures were read before the first complete sync", BEHIND_WHY)
    if last_success is None:
        return at(NEVER, "No successful sync of every list yet" if any_read else "No successful sync yet", status.note or "", NOT_COMPLETE if any_read else None)
    if not known:
        return at(UNAVAILABLE, NO_TIME, "The stored time cannot be read or lies in the future. Please check the clock of the computer that runs the service.", UNREADABLE)
    age, late = now - parse_utc(last_success), status.stale or status.state == sm.STALE
    if not status.automatic or behind:                   # otherwise the service compares the age with its own interval
        late = late or age > _limits.stale_after
    if behind and not late:
        return at(BEHIND, when_text(last_success, now, "Data shown here"), BEHIND_WHY)
    return at(STALE if late else OLD if not status.automatic and age > _limits.old_after else FRESH, when, status.note or "")

class FreshnessBar(QFrame, Themed):
    def __init__(self, tokens: Tokens, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("freshness_bar")
        self.status: sm.SyncStatus | None = None
        self.last_success: str | None = None
        self._asked = self._any_read = self._behind = False
        self._missing: tuple[str, ...] = ()
        self.shown = judge(None, None, utc_now(), asked=False)
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 11, 16, 11)
        row.setSpacing(13)
        self.icon = IconTile(self.shown.icon, self.shown.role, tokens, 34, 18)
        words = QVBoxLayout()
        words.setSpacing(1)
        words.addStretch(1)
        self.title_label, self.when_label, self.detail_label = (self._label(n) for n in ("freshness_title", "freshness_when", "freshness_detail"))
        for label in (self.title_label, self.when_label, self.detail_label):
            label.setWordWrap(True)
            words.addWidget(label)
        words.addStretch(1)
        side = QVBoxLayout()
        side.setSpacing(5)
        self.automatic_chip = StatusChip(AUTOMATIC[False][1], "neutral", tokens)
        self.next_label = self._label("next_sync")
        self.next_label.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        self.next_label.hide()
        self.refreshed_label = self._label("last_refreshed")
        self.refreshed_label.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        side.addWidget(self.automatic_chip, 0, Qt.AlignRight)
        side.addWidget(self.next_label, 0, Qt.AlignRight)
        side.addWidget(self.refreshed_label, 0, Qt.AlignRight)
        row.addWidget(self.icon, 0, Qt.AlignVCenter)
        row.addLayout(words, 1)
        row.addLayout(side, 0)
        self.automatic_chip.hide()
        self.show_refreshed(None)
        self._clock = QTimer(self)                       # the age keeps counting between two answers of the service
        self._clock.setInterval(CLOCK_MS)
        self._clock.timeout.connect(self._show)
        self._clock.start()
        self._show()
        self._restyle()

    @staticmethod
    def _label(name: str) -> QLabel:
        label = QLabel("")
        label.setObjectName(name)
        label.setTextFormat(Qt.PlainText)
        return label

    def show_status(self, status: sm.SyncStatus | None, last_success: str | None, *, asked: bool, any_read: bool, behind: bool = False,
                    missing: tuple[str, ...] = ()) -> None:
        self.status, self.last_success, self._asked, self._any_read = status, last_success, asked, any_read
        self._behind, self._missing = behind, missing
        self.automatic_chip.setVisible(status is not None)
        if status is not None:
            self.automatic_chip.set_state(*AUTOMATIC[status.automatic])
        self._show()

    def show_refreshed(self, moment: datetime | None) -> None:
        self.refreshed_label.setText("Screen not refreshed yet" if moment is None else f"Screen refreshed {(moment + IST):%H:%M:%S} IST")

    def stop(self) -> None:
        self._clock.stop()

    def _show(self) -> None:
        before, self.shown = self.shown, judge(self.status, self.last_success, utc_now(), asked=self._asked, any_read=self._any_read, behind=self._behind, missing=self._missing)
        found = self.shown
        self.title_label.setText(found.title)
        self.when_label.setText(found.when)
        self.detail_label.setText(found.detail)
        self.detail_label.setVisible(bool(found.detail))
        upcoming = next_text(self.status, utc_now())
        self.next_label.setText(upcoming)
        self.next_label.setVisible(bool(upcoming))
        self.setAccessibleName(f"{found.title}. {found.when}")
        self.setAccessibleDescription(found.detail)
        if (before.role, before.icon) != (found.role, found.icon):
            self.icon.set_look(found.icon, found.role)
            self._restyle()

    def _restyle(self) -> None:
        t, role = self.tokens, self.shown.role
        self.icon.set_tokens(t)
        self.setStyleSheet(f"QFrame#freshness_bar {{ background: {t['surface']}; border: {t['border_width']}px solid {t['border']}; border-radius: {t['radius_lg']}px; }}")
        css = lambda colour, size, weight="weight_regular": f"color: {t[colour]}; font-size: {t[size]}pt; font-weight: {t[weight]}; background: transparent; border: none;"
        self.title_label.setStyleSheet(css("text" if role in ("normal", "neutral") else role, "font_body", "weight_semibold"))
        self.when_label.setStyleSheet(css("text_secondary", "font_body"))
        self.detail_label.setStyleSheet(css("text_muted", "font_caption"))
        for label in (self.next_label, self.refreshed_label):
            label.setStyleSheet(css("text_muted", "font_caption"))
