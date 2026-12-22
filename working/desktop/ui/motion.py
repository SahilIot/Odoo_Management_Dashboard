"""One place that decides whether the interface moves, and the only helpers that start an animation.

Motion is off when the desktop asks for reduced motion (Qt 6.10 or newer reports it) or when the application is started with
``--reduce-motion``. With motion off every helper jumps straight to the final state, so nothing depends on an animation finishing.
"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QEasingCurve, QObject, QVariantAnimation
from PySide6.QtGui import QGuiApplication

_forced_off = False


def reduce_motion(on: bool = True) -> None:
    global _forced_off
    _forced_off = bool(on)


def enabled() -> bool:
    if _forced_off:
        return False
    app = QGuiApplication.instance()
    if app is None:
        return False
    hints = getattr(app.styleHints(), "accessibility", None)
    preference = getattr(hints(), "motionPreference", None) if hints is not None else None
    return preference is None or "reduce" not in str(preference()).lower()


class Tween(QObject):
    """A number that moves smoothly to its next target and reports every step. Starting again continues from where it is now."""

    def __init__(self, on_value: Callable[[float], None], duration: int, value: float = 0.0, parent: QObject | None = None,
                 on_done: Callable[[], None] | None = None):
        super().__init__(parent)
        self.value = float(value)
        self._on_value, self._on_done = on_value, on_done
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(int(duration))
        self._animation.setEasingCurve(QEasingCurve.OutCubic)
        self._animation.valueChanged.connect(self._step)
        self._animation.finished.connect(self._finished)

    @property
    def running(self) -> bool:
        return self._animation.state() == QVariantAnimation.Running

    def jump(self, value: float) -> None:
        self._animation.stop()
        self._step(value)

    def to(self, target: float) -> None:
        self._animation.stop()
        if not enabled() or self.value == float(target):
            self._step(target)
            self._finished()
            return
        self._animation.setStartValue(self.value)
        self._animation.setEndValue(float(target))
        self._animation.start()

    def _step(self, value) -> None:
        if value is not None:
            self.value = float(value)
            self._on_value(self.value)

    def _finished(self) -> None:
        if self._on_done is not None:
            self._on_done()
