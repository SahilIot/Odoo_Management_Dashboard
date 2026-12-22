"""Design system for the desktop client (Stage 7B.1a): Light and Dark design tokens, palette and stylesheet builders and a
WCAG contrast validator.

Nothing here touches ``QApplication``: there is no global theme switch and nothing is stored anywhere. Components receive a token
mapping (``get_tokens("light")`` or ``get_tokens("dark")``) and style themselves from it. Integration is a later stage.

The two themes are designed separately, not by inverting one another: Dark uses deep navy and slate surfaces that become lighter
as they rise, brighter accent and state hues, and dark warm tints behind warnings. Both define exactly the same keys.

Contrast rules checked by :func:`validate_theme` (WCAG 2.1):
* normal text 4.5:1, large text (the KPI figure and titles) 3:1;
* ``border_strong`` (the outline of buttons, inputs and the segmented control) and ``focus`` 3:1 against the surfaces they sit on;
* ``border`` and ``divider`` are decorative card edges and separators, so they are deliberately subtle and are not held to 3:1;
* status meaning is never carried by colour alone: components pair every state colour with an icon and a text label.
"""
from __future__ import annotations

import re
from string import Template
from types import MappingProxyType
from typing import Mapping

from PySide6.QtGui import QColor, QPalette

THEME_LIGHT, THEME_DARK = "light", "dark"
THEME_NAMES = (THEME_LIGHT, THEME_DARK)
STATES = ("normal", "warning", "overdue", "info", "neutral")
ACCENTS = ("coral", "amber", "rose", "emerald")           # one accent per dashboard function; identification only, never a status on its own
FONT_FAMILY = '"Inter", "Roboto", "Manrope", "Segoe UI", "Ubuntu", "Noto Sans", sans-serif'
NORMAL_TEXT_MIN, LARGE_TEXT_MIN, UI_COMPONENT_MIN = 4.5, 3.0, 3.0

# ---- scales shared by both themes (typography in points, everything else in pixels, on a 4 px grid) ----------------------------
SCALE: dict[str, float | int] = {
    "font_caption": 9.0, "font_body": 10.0, "font_subtitle": 11.5, "font_title": 19.0, "font_kpi": 23.0, "font_count": 27.0,
    "weight_regular": 400, "weight_medium": 500, "weight_semibold": 600, "weight_bold": 700,
    "space_1": 4, "space_2": 8, "space_3": 12, "space_4": 16, "space_5": 20, "space_6": 24, "space_8": 32,
    "radius_sm": 6, "radius_md": 8, "radius_lg": 12, "radius_pill": 10,
    "control_height": 34, "control_height_sm": 30, "row_height": 48, "table_header_height": 40,
    "icon_sm": 16, "icon_md": 20, "icon_lg": 24, "kpi_min_height": 96, "card_padding": 16, "border_width": 1, "focus_width": 2,
    "chart_bar_height": 10, "chart_row_height": 30,
    "motion_fast": 130, "motion_normal": 180, "motion_count": 650,      # milliseconds
}

# ---- colours ---------------------------------------------------------------------------------------------------------------------
_LIGHT_COLORS: dict[str, str] = {
    "bg": "#f4f6fa", "surface": "#ffffff", "surface_alt": "#f8f9fc",
    "border": "#e2e7ef", "border_strong": "#76849a", "divider": "#eaeef4", "focus": "#2857c5",
    "text": "#141c2e", "text_secondary": "#3f4b60", "text_muted": "#5a667b", "text_on_accent": "#ffffff",
    "accent": "#2857c5", "accent_hover": "#1f48a8", "accent_soft": "#e9effc",
    "button_primary_bg": "#2857c5", "button_primary_fg": "#ffffff", "button_primary_hover": "#1f48a8",
    "button_secondary_bg": "#ffffff", "button_secondary_fg": "#1f2a40", "button_secondary_hover": "#f0f3f9",
    "disabled_bg": "#e9edf3", "disabled_fg": "#6b788c", "selection_bg": "#dbe6fb", "selection_fg": "#172033",
    "track": "#e3e8f0",
    "normal": "#14703a", "normal_soft": "#e4f4ea", "normal_border": "#2f7d50",
    "warning": "#8a5300", "warning_soft": "#fdf1dc", "warning_border": "#9c6300",
    "overdue": "#b3261e", "overdue_soft": "#fce9e7", "overdue_border": "#b3261e",
    "info": "#1f5fa8", "info_soft": "#e5f0fb", "info_border": "#2a6db8",
    "neutral": "#455268", "neutral_soft": "#e6eaf2", "neutral_border": "#667388",
    "side_bg": "#101a30", "side_text": "#c6d0e3", "side_active": "#1f2d4d", "side_accent": "#86aeff",
    "border_control": "#cbd3e0", "row_hover": "#eef3fd", "side_muted": "#8d9bb8", "side_border": "#22304f", "skeleton": "#e6ebf3", "shadow": "#1b2b4d",
    "coral": "#bf3a29", "coral_soft": "#fdebe7", "coral_border": "#d3604f",
    "amber": "#925500", "amber_soft": "#fdf1dc", "amber_border": "#ad6b0c",
    "rose": "#bb2352", "rose_soft": "#fce8ee", "rose_border": "#cf4a73",
    "emerald": "#0b6e4f", "emerald_soft": "#e2f5ed", "emerald_border": "#2a8a69",
}
_DARK_COLORS: dict[str, str] = {
    "bg": "#0d1424", "surface": "#151e31", "surface_alt": "#19233a",
    "border": "#27334b", "border_strong": "#7586a3", "divider": "#212c43", "focus": "#9dbdff",
    "text": "#e8edf6", "text_secondary": "#c0cade", "text_muted": "#98a6bf", "text_on_accent": "#0b1220",
    "accent": "#86aeff", "accent_hover": "#a1c0ff", "accent_soft": "#1e2f55",
    "button_primary_bg": "#86aeff", "button_primary_fg": "#0b1220", "button_primary_hover": "#a1c0ff",
    "button_secondary_bg": "#1c2740", "button_secondary_fg": "#e7ecf3", "button_secondary_hover": "#25324f",
    "disabled_bg": "#1a2338", "disabled_fg": "#8391a5", "selection_bg": "#24396a", "selection_fg": "#e7ecf3",
    "track": "#27334b",
    "normal": "#5fd08a", "normal_soft": "#17301f", "normal_border": "#4aa86f",
    "warning": "#f0b45a", "warning_soft": "#33270f", "warning_border": "#c8923f",
    "overdue": "#ff8a80", "overdue_soft": "#3a1a18", "overdue_border": "#e0675d",
    "info": "#7db8f5", "info_soft": "#16283a", "info_border": "#5c9ad6",
    "neutral": "#b4bfce", "neutral_soft": "#232c3a", "neutral_border": "#8b99ad",
    "side_bg": "#090f1c", "side_text": "#a9b6cd", "side_active": "#1a2540", "side_accent": "#86aeff",
    "border_control": "#3a4865", "row_hover": "#1d2944", "side_muted": "#8593ae", "side_border": "#1b2640", "skeleton": "#222d45", "shadow": "#02050c",
    "coral": "#ff9583", "coral_soft": "#3b2027", "coral_border": "#d9705f",
    "amber": "#f3b95f", "amber_soft": "#352a1c", "amber_border": "#c8923f",
    "rose": "#ff8fab", "rose_soft": "#3a1f33", "rose_border": "#dc6a89",
    "emerald": "#62d3a8", "emerald_soft": "#14332f", "emerald_border": "#43a582",
}

LIGHT: Mapping[str, str | float | int] = MappingProxyType({**_LIGHT_COLORS, **SCALE})
DARK: Mapping[str, str | float | int] = MappingProxyType({**_DARK_COLORS, **SCALE})
_THEMES = {THEME_LIGHT: LIGHT, THEME_DARK: DARK}
COLOR_KEYS = tuple(_LIGHT_COLORS)


def get_tokens(name: str) -> Mapping[str, str | float | int]:
    """The (read-only) token set of one theme. Unknown names are an error, never a silent fallback."""
    try:
        return _THEMES[name]
    except (KeyError, TypeError):
        raise ValueError(f"unknown theme {name!r}; expected one of {THEME_NAMES}") from None


def state_colors(tokens: Mapping[str, object], state: str) -> tuple[str, str, str]:
    """(foreground, soft background, border) of one semantic state."""
    if state not in STATES:
        raise ValueError(f"unknown state {state!r}; expected one of {STATES}")
    return str(tokens[state]), str(tokens[f"{state}_soft"]), str(tokens[f"{state}_border"])


# ---- contrast ----------------------------------------------------------------------------------------------------------------------
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def relative_luminance(color: str) -> float:
    if not isinstance(color, str) or not _HEX.match(color):
        raise ValueError(f"expected a #rrggbb colour, got {color!r}")

    def channel(i: int) -> float:
        c = int(color[i:i + 2], 16) / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5)


def contrast_ratio(foreground: str, background: str) -> float:
    """WCAG 2.1 contrast ratio, 1.0 (identical) to 21.0 (black on white)."""
    a, b = relative_luminance(foreground), relative_luminance(background)
    light, dark = max(a, b), min(a, b)
    return (light + 0.05) / (dark + 0.05)


def _requirements() -> list[tuple[str, str, float, str]]:
    """(foreground key, background key, minimum ratio, description)."""
    req: list[tuple[str, str, float, str]] = []
    for fg, minimum, what in (("text", NORMAL_TEXT_MIN, "text"), ("text_secondary", NORMAL_TEXT_MIN, "secondary text"),
                              ("text_muted", NORMAL_TEXT_MIN, "muted text")):
        for bg in ("bg", "surface", "surface_alt"):
            req.append((fg, bg, minimum, f"{what} on {bg}"))
    req += [("text_on_accent", "accent", NORMAL_TEXT_MIN, "text on the accent colour"),
            ("button_primary_fg", "button_primary_bg", NORMAL_TEXT_MIN, "primary button text"),
            ("button_primary_fg", "button_primary_hover", NORMAL_TEXT_MIN, "primary button text (hover)"),
            ("button_secondary_fg", "button_secondary_bg", NORMAL_TEXT_MIN, "secondary button text"),
            ("button_secondary_fg", "button_secondary_hover", NORMAL_TEXT_MIN, "secondary button text (hover)"),
            ("selection_fg", "selection_bg", NORMAL_TEXT_MIN, "selected text"),
            ("text", "accent_soft", NORMAL_TEXT_MIN, "text on the soft accent"),
            ("accent", "surface", NORMAL_TEXT_MIN, "accent text on surface"),
            ("accent", "accent_soft", NORMAL_TEXT_MIN, "accent text on the soft accent"),
            ("disabled_fg", "disabled_bg", UI_COMPONENT_MIN, "disabled text"),
            ("side_text", "side_bg", NORMAL_TEXT_MIN, "sidebar text"), ("side_text", "side_active", NORMAL_TEXT_MIN, "sidebar text, active item"),
            ("side_accent", "side_bg", UI_COMPONENT_MIN, "sidebar accent mark"),
            ("border_strong", "surface", UI_COMPONENT_MIN, "control outline on surface"),
            ("border_strong", "bg", UI_COMPONENT_MIN, "control outline on the page"),
            ("border_strong", "surface_alt", UI_COMPONENT_MIN, "control outline on the alternate surface"),
            ("focus", "surface", UI_COMPONENT_MIN, "focus indicator on surface"), ("focus", "bg", UI_COMPONENT_MIN, "focus indicator on the page"),
            ("focus", "surface_alt", UI_COMPONENT_MIN, "focus indicator on the alternate surface"),
            ("accent", "bg", UI_COMPONENT_MIN, "accent marks on the page")]
    req += [("side_muted", "side_bg", NORMAL_TEXT_MIN, "sidebar captions"), ("text", "row_hover", NORMAL_TEXT_MIN, "text on a hovered row"),
            ("text_muted", "row_hover", NORMAL_TEXT_MIN, "muted text on a hovered row"), ("accent", "row_hover", NORMAL_TEXT_MIN, "links on a hovered row"),
            ("accent", "surface_alt", NORMAL_TEXT_MIN, "links on an alternate row"), ("accent", "selection_bg", NORMAL_TEXT_MIN, "links on a selected row"),
            ("text_secondary", "selection_bg", NORMAL_TEXT_MIN, "secondary text on a selected row")]
    for s in (*STATES, *ACCENTS):
        req += [(s, f"{s}_soft", NORMAL_TEXT_MIN, f"{s} text on its tint"), (s, "surface", NORMAL_TEXT_MIN, f"{s} text on surface"),
                (s, "bg", NORMAL_TEXT_MIN, f"{s} text on the page"), (f"{s}_border", "surface", UI_COMPONENT_MIN, f"{s} outline on surface"),
                (f"{s}_border", f"{s}_soft", UI_COMPONENT_MIN, f"{s} outline on its tint")]
    # Large text (KPI figures, titles) is only required to reach 3:1, but the design uses the same colours as for body text,
    # so they are held to the stricter 4.5:1 above.
    return req


def validate_theme(tokens: Mapping[str, object]) -> list[str]:
    """Every contrast requirement the theme fails, as readable sentences. An empty list means the theme is accessible."""
    problems: list[str] = []
    for fg, bg, minimum, what in _requirements():
        ratio = contrast_ratio(str(tokens[fg]), str(tokens[bg]))
        if ratio < minimum:
            problems.append(f"{what}: {fg} {tokens[fg]} on {bg} {tokens[bg]} is {ratio:.2f}:1, needs {minimum}:1")
    return problems


def missing_or_extra_keys(a: Mapping[str, object], b: Mapping[str, object]) -> tuple[set[str], set[str]]:
    return set(a) - set(b), set(b) - set(a)


# ---- palette -----------------------------------------------------------------------------------------------------------------------
def build_palette(tokens: Mapping[str, object]) -> QPalette:
    """A QPalette from the tokens, so un-styled widgets (and native dialogs) follow the theme too."""
    p = QPalette()
    for role, key in ((QPalette.Window, "bg"), (QPalette.WindowText, "text"), (QPalette.Base, "surface"),
                      (QPalette.AlternateBase, "surface_alt"), (QPalette.Text, "text"), (QPalette.Button, "button_secondary_bg"),
                      (QPalette.ButtonText, "button_secondary_fg"), (QPalette.Highlight, "selection_bg"),
                      (QPalette.HighlightedText, "selection_fg"), (QPalette.ToolTipBase, "surface"), (QPalette.ToolTipText, "text"),
                      (QPalette.PlaceholderText, "text_muted"), (QPalette.Link, "accent"), (QPalette.BrightText, "text_on_accent")):
        p.setColor(role, QColor(str(tokens[key])))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(str(tokens["disabled_fg"])))
    p.setColor(QPalette.Disabled, QPalette.Button, QColor(str(tokens["disabled_bg"])))
    return p


# ---- stylesheet ----------------------------------------------------------------------------------------------------------------------
_APP_QSS = Template("""
QWidget { color: ${text}; font-family: ${font_family}; font-size: ${font_body}pt; }
QMainWindow, QDialog { background: ${bg}; }
QToolTip { background: ${surface}; color: ${text}; border: ${border_width}px solid ${border_strong}; padding: ${space_1}px ${space_2}px; }
QLabel { background: transparent; }
QPushButton { background: ${button_secondary_bg}; color: ${button_secondary_fg}; border: ${border_width}px solid ${border_control};
  border-radius: ${radius_md}px; min-height: ${control_height_sm}px; padding: 0 ${space_4}px; font-weight: ${weight_medium}; }
QPushButton:hover { background: ${button_secondary_hover}; border-color: ${border_strong}; }
QPushButton:pressed { background: ${accent_soft}; border-color: ${accent}; }
QPushButton:focus { border: ${focus_width}px solid ${focus}; }
QPushButton:disabled { background: ${disabled_bg}; color: ${disabled_fg}; border-color: ${border}; }
QPushButton[variant="primary"] { background: ${button_primary_bg}; color: ${button_primary_fg}; border-color: ${button_primary_bg}; }
QPushButton[variant="primary"]:hover { background: ${button_primary_hover}; border-color: ${button_primary_hover}; }
QPushButton[variant="primary"]:disabled { background: ${disabled_bg}; color: ${disabled_fg}; border-color: ${border}; }
QLineEdit, QComboBox, QSpinBox, QDateEdit { background: ${surface}; color: ${text}; border: ${border_width}px solid ${border_strong};
  border-radius: ${radius_md}px; min-height: ${control_height_sm}px; padding: 0 ${space_2}px; selection-background-color: ${selection_bg};
  selection-color: ${selection_fg}; }
QComboBox { padding-right: ${space_6}px; }
QComboBox::drop-down { border: none; width: ${space_6}px; }
QComboBox::down-arrow { image: none; }
QComboBox QAbstractItemView { background: ${surface}; color: ${text}; border: ${border_width}px solid ${border_strong}; outline: 0;
  padding: ${space_1}px; selection-background-color: ${selection_bg}; selection-color: ${selection_fg}; }
QComboBox QAbstractItemView::item { min-height: ${control_height_sm}px; padding: 0 ${space_2}px; border-radius: ${radius_sm}px; }
QComboBox QAbstractItemView::item:selected, QComboBox QAbstractItemView::item:hover { background: ${selection_bg}; color: ${selection_fg}; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDateEdit:focus { border: ${focus_width}px solid ${focus}; }
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDateEdit:disabled { background: ${disabled_bg}; color: ${disabled_fg}; border-color: ${border}; }
QTableView, QTableWidget { background: ${surface}; alternate-background-color: ${surface_alt}; color: ${text}; border: none;
  gridline-color: transparent; selection-background-color: ${selection_bg}; selection-color: ${selection_fg}; outline: 0; }
QHeaderView::section { background: ${surface}; color: ${text_muted}; border: none; border-bottom: ${border_width}px solid ${border};
  padding: 0 ${space_3}px; min-height: ${table_header_height}px; font-weight: ${weight_semibold}; font-size: ${font_caption}pt; }
QMenu { background: ${surface}; color: ${text}; border: ${border_width}px solid ${border_strong}; padding: ${space_1}px; }
QMenu::item { padding: ${space_2}px ${space_4}px; border-radius: ${radius_sm}px; }
QMenu::item:selected { background: ${selection_bg}; color: ${selection_fg}; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: ${border_control}; border-radius: 5px; min-height: 36px; }
QScrollBar::handle:vertical:hover { background: ${border_strong}; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 0; }
QScrollBar::handle:horizontal { background: ${border_strong}; border-radius: 5px; min-width: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
""")


def build_stylesheet(tokens: Mapping[str, object]) -> str:
    """The application stylesheet for one theme. Raises ``KeyError`` if a placeholder has no token, so nothing is ever left
    unresolved. (Not applied anywhere in 7B.1a.)"""
    return _APP_QSS.substitute({**tokens, "font_family": FONT_FAMILY}).strip() + "\n"
