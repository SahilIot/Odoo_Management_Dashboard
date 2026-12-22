
from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QFont, QFontDatabase

FONT_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"
FONT_FILES = ("Inter-Regular.ttf", "Inter-Medium.ttf", "Inter-SemiBold.ttf", "Inter-Bold.ttf")
_loaded: bool | None = None


def load_fonts() -> bool:
    global _loaded
    if _loaded is None:
        _loaded = all([QFontDatabase.addApplicationFont(str(FONT_DIR / name)) != -1 for name in FONT_FILES])
    return _loaded


def figures(font: QFont) -> QFont:
    font = QFont(font)
    if hasattr(QFont, "Tag") and hasattr(font, "setFeature"):
        font.setFeature(QFont.Tag("tnum"), 1)
    return font
