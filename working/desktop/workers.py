"""Run blocking calls (HTTP) on a thread pool and deliver results on the GUI thread.

Results are emitted through a signal of ``TaskRunner`` itself, which lives in the GUI thread and has a
real Qt slot as receiver, so Qt queues the delivery onto the GUI thread. The GUI never waits for the network.
"""
from __future__ import annotations

import itertools
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot


class _Job(QRunnable):
    def __init__(self, runner: "TaskRunner", task_id: int, fn: Callable[[], Any]):
        super().__init__()
        self.setAutoDelete(True)
        self._runner, self._task_id, self._fn = runner, task_id, fn

    def run(self) -> None:
        try:
            result = self._fn()
        except BaseException as exc:                      # delivered to the GUI thread, never lost
            self._runner._outcome.emit(self._task_id, False, exc)
        else:
            self._runner._outcome.emit(self._task_id, True, result)


class TaskRunner(QObject):
    _outcome = Signal(int, bool, object)

    def __init__(self, parent: QObject | None = None, *, max_threads: int = 4):
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max_threads)
        self._ids = itertools.count(1)
        self._callbacks: dict[int, tuple[Callable[[Any], None] | None, Callable[[BaseException], None] | None]] = {}
        self._outcome.connect(self._deliver)

    def submit(self, fn: Callable[[], Any], on_success: Callable[[Any], None] | None = None,
               on_error: Callable[[BaseException], None] | None = None) -> int:
        task_id = next(self._ids)
        self._callbacks[task_id] = (on_success, on_error)
        self._pool.start(_Job(self, task_id, fn))
        return task_id

    @property
    def pending(self) -> int:
        return len(self._callbacks)

    @Slot(int, bool, object)
    def _deliver(self, task_id: int, ok: bool, payload: Any) -> None:
        callbacks = self._callbacks.pop(task_id, None)
        if callbacks is None:
            return
        handler = callbacks[0] if ok else callbacks[1]
        if handler is not None:
            handler(payload)

    def cancel_callbacks(self) -> None:
        """Forget every pending callback (used when a window is closed); running jobs just finish silently."""
        self._callbacks.clear()

    def shutdown(self, timeout_ms: int = 3000) -> None:
        self.cancel_callbacks()
        self._pool.waitForDone(timeout_ms)
