# Keeps the figures of Project Stage Aging up to date: a small read-only question every minute, and a new reading only when something has changed.
from __future__ import annotations
import time
from PySide6.QtCore import QObject, QTimer, Signal
from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.api.project_models import ProjectOverview, ProjectStatus
from desktop.workers import TaskRunner

ASK_EVERY_MS = 60_000
SOON_MS = (10_000, 25_000)                               # after a Refresh that also asked for a sync: look sooner whether it brought something
READ_AGAIN_AFTER = 15 * 60                               # seconds: the days in a stage grow without any change

class ProjectFeed(QObject):
    changed = Signal(object)                             # ProjectOverview
    failed = Signal(str)                                 # why it could not be read
    session_expired = Signal()

    def __init__(self, api: ApiClient, runner: TaskRunner, parent: QObject | None = None):
        super().__init__(parent)
        self._api, self._runner = api, runner
        self.overview: ProjectOverview | None = None
        self.busy = False
        self._read_at = 0.0
        self._closed = False
        self._timer = QTimer(self)
        self._timer.setInterval(ASK_EVERY_MS)
        self._timer.timeout.connect(self.ask)

    def start(self) -> None:
        self._timer.start()
        self.reload()

    def stop(self) -> None:
        self._closed = True
        self._timer.stop()

    def ask_soon(self) -> None:
        for wait in SOON_MS:
            QTimer.singleShot(wait, self, self.ask)

    def ask(self) -> None:
        if self._closed:
            return
        if self.overview is None or time.monotonic() - self._read_at > READ_AGAIN_AFTER:
            self.reload()
        elif not self.busy:
            self._runner.submit(self._api.get_project_status, self._told, self._ask_failed)

    def _told(self, status: ProjectStatus) -> None:
        if not self._closed and (self.overview is None or status.version != self.overview.status.version):
            self.reload()

    def _ask_failed(self, exc: BaseException) -> None:   # the figures on screen stay; the next question follows in a minute
        if isinstance(exc, SessionExpired) and not self._closed:
            self.session_expired.emit()

    def reload(self) -> None:
        if self.busy or self._closed:
            return
        self.busy = True
        self._runner.submit(self._api.get_project_overview, self._arrived, self._read_failed)

    def _arrived(self, data: ProjectOverview) -> None:
        self.busy = False
        if not self._closed:
            self.overview, self._read_at = data, time.monotonic()
            self.changed.emit(data)

    def _read_failed(self, exc: BaseException) -> None:
        self.busy = False
        if self._closed:
            return
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
        else:
            self.failed.emit(exc.message if isinstance(exc, ApiError) else "Something went wrong.")
