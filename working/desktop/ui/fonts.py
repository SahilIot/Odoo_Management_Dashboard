"""The interface typeface: Inter (SIL Open Font License, see ``desktop/assets/fonts/OFL.txt``), loaded from the application folder.

If the files are missing the stylesheet falls back to the fonts installed on the computer, so the application always starts.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QFont, QFontDatabase

FONT_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"
FONT_FILES = ("Inter-Regular.ttf", "Inter-Medium.ttf", "Inter-SemiBold.ttf", "Inter-Bold.ttf")
_loaded: bool | None = None


def load_fonts() -> bool:
    """Registers the bundled weights once. True when all of them are available."""
    global _loaded
    if _loaded is None:
        _loaded = all([QFontDatabase.addApplicationFont(str(FONT_DIR / name)) != -1 for name in FONT_FILES])
    return _loaded


def figures(font: QFont) -> QFont:
    """The same font with equal-width digits, so numbers line up in columns and do not jitter while counting."""
    font = QFont(font)
    if hasattr(QFont, "Tag") and hasattr(font, "setFeature"):
        font.setFeature(QFont.Tag("tnum"), 1)
    return font
