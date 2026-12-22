"""Application shell parts: sidebar with painted icons and live counts, header bar, an eliding label and the shell stylesheet rules.

The sidebar is still a ``QListWidget`` whose item text is exactly the section title; icons are painted by a delegate from theme tokens,
so item text, selection and keyboard behaviour are the ones Qt provides. Nothing here talks to the API or stores anything.
"""
from __future__ import annotations

from string import Template
from typing import Callable, Mapping

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
                               QSizePolicy, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

from desktop.ui import motion
from desktop.ui.fonts import figures
from desktop.ui.icons import draw_icon, icon_pixmap, themed_icon
from desktop.ui.responsive import PAGE_PADDING, RAIL_WIDTH, SIDEBAR_WIDTH
from desktop.ui.widgets import SegmentedControl, Themed

Tokens = Mapping[str, object]
BRAND_NAME = "Odoo Management Dashboard"
ICON_ROLE, COUNT_ROLE = Qt.UserRole + 1, Qt.UserRole + 2
SECTION_ICONS = {"dashboard": "dashboard", "nem": "truck", "ready": "inventory", "aging": "alert_shield", "gr": "receipt"}
THEME_OPTIONS = (("light", "Light"), ("dark", "Dark"))
THEME_ICONS = {"light": "sun", "dark": "moon"}


def icon_for_section(key: str) -> str:
    return SECTION_ICONS.get(key, "chevron_right")


def _px(tokens: Tokens, key: str) -> int:
    return int(tokens[key])  # type: ignore[arg-type]


# ---- stylesheet rules the generic builder does not have ------------------------------------------------------------------------------
_SHELL_QSS = Template("""
QWidget#login_root, QWidget#shell_root { background: ${bg}; }
QFrame#NavPanel { background: ${side_bg}; border: none; }
QListWidget#sidebar, QListWidget#operations_nav { background: ${side_bg}; border: none; outline: 0; }
QLabel#nav_brand { color: ${side_text}; background: transparent; font-size: ${font_body}pt; font-weight: ${weight_semibold}; }
QLabel#nav_caption { color: ${side_muted}; background: transparent; font-size: ${font_caption}pt; font-weight: ${weight_medium}; }
QFrame#nav_line { background: ${side_border}; border: none; }
QPushButton#nav_collapse { background: transparent; color: ${side_muted}; border: ${border_width}px solid transparent; border-radius: ${radius_md}px;
  text-align: left; padding: 0 ${space_3}px; font-size: ${font_caption}pt; min-height: ${control_height}px; }
QPushButton#nav_collapse:hover { background: ${side_active}; color: ${side_text}; }
QPushButton#nav_collapse:focus { border: ${focus_width}px solid ${side_accent}; }
QLabel#page_title { font-size: ${font_title}pt; font-weight: ${weight_bold}; color: ${text}; }
QLabel#pending_message { font-size: ${font_subtitle}pt; font-weight: ${weight_semibold}; color: ${text}; }
QLabel#pending_detail, QLabel#status { color: ${text_secondary}; }
QLabel#login_title { font-size: ${font_title}pt; font-weight: ${weight_semibold}; color: ${text}; background: transparent; }
QLabel#login_brand_name { font-size: ${font_caption}pt; font-weight: ${weight_semibold}; color: ${text_muted}; background: transparent; }
QLabel#login_field_label { font-size: ${font_caption}pt; font-weight: ${weight_semibold}; color: ${text_secondary}; background: transparent; }
QLabel#login_message { font-size: ${font_body}pt; background: transparent; }
QLabel#login_message[kind="error"] { color: ${overdue}; font-weight: ${weight_semibold}; }
QLabel#login_message[kind="info"] { color: ${info}; font-weight: ${weight_semibold}; }
QProgressBar { background: ${track}; border: none; border-radius: 2px; min-height: 4px; max-height: 4px; }
QProgressBar::chunk { background: ${accent}; border-radius: 2px; }
""")


def shell_stylesheet(tokens: Tokens) -> str:
    """Extra application-wide rules for the shell, login and generic page labels. ``KeyError`` if a token is missing."""
    return _SHELL_QSS.substitute({k: v for k, v in tokens.items()}).strip() + "\n"


# ---- eliding label ------------------------------------------------------------------------------------------------------------------
class ElidedLabel(QLabel):
    """A single-line plain-text label that is *painted* elided when too narrow. ``text()`` always returns the full text."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setTextFormat(Qt.PlainText)
        self.setWordWrap(False)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setToolTip(text)

    def setText(self, text: str) -> None:  # noqa: N802
        super().setText(text)
        self.setToolTip(text)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(24, super().minimumSizeHint().height())

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 2, super().sizeHint().height())

    def is_elided(self) -> bool:
        return self.fontMetrics().horizontalAdvance(self.text()) > self.width()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        elided = self.fontMetrics().elidedText(self.text(), Qt.ElideRight, max(0, self.width()))
        self.style().drawItemText(p, self.rect(), int(Qt.AlignVCenter | Qt.AlignLeft), self.palette(), self.isEnabled(), elided,
                                  self.foregroundRole())
        p.end()


# ---- sidebar --------------------------------------------------------------------------------------------------------------------------
class NavDelegate(QStyledItemDelegate):
    """Paints one navigation row: icon, text (expanded mode only), hover, active and keyboard-focus states."""

    ROW_HEIGHT = 42

    def __init__(self, tokens_provider: Callable[[], Tokens], parent=None):
        super().__init__(parent)
        self._tokens = tokens_provider
        self.rail = False

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        return QSize(RAIL_WIDTH if self.rail else SIDEBAR_WIDTH, self.ROW_HEIGHT)

    def paint(self, painter: QPainter, option, index) -> None:
        t = self._tokens()
        selected = bool(option.state & QStyle.State_Selected)
        hover = bool(option.state & QStyle.State_MouseOver)
        enabled = bool(option.state & QStyle.State_Enabled)
        focused = bool(option.state & QStyle.State_HasFocus)
        row = QRectF(option.rect).adjusted(8, 2, -8, -2)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if not enabled:
            painter.setOpacity(0.45)
        active = QColor(str(t["side_active"]))
        if selected:
            painter.setPen(Qt.NoPen)
            painter.setBrush(active)
            painter.drawRoundedRect(row, _px(t, "radius_md"), _px(t, "radius_md"))
            painter.setBrush(QColor(str(t["side_accent"])))
            painter.drawRoundedRect(QRectF(row.left(), row.top() + 8, 3, row.height() - 16), 1.5, 1.5)
        elif hover and enabled:
            soft = QColor(active)
            soft.setAlpha(150)
            painter.setPen(Qt.NoPen)
            painter.setBrush(soft)
            painter.drawRoundedRect(row, _px(t, "radius_md"), _px(t, "radius_md"))
        if focused:
            painter.setPen(QPen(QColor(str(t["side_accent"])), _px(t, "focus_width")))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(row.adjusted(1, 1, -1, -1), _px(t, "radius_md"), _px(t, "radius_md"))
        colour = str(t["side_accent"] if selected else t["side_text"])
        size = _px(t, "icon_md")
        dpr = painter.device().devicePixelRatioF() if hasattr(painter.device(), "devicePixelRatioF") else 1.0
        pm = icon_pixmap(str(index.data(ICON_ROLE) or "chevron_right"), colour, size, max(1.0, dpr))
        icon_x = row.center().x() - size / 2 if self.rail else row.left() + 14
        painter.drawPixmap(int(icon_x), int(row.center().y() - size / 2), pm)
        if not self.rail:
            font = painter.font()
            font.setPointSizeF(float(t["font_body"]))  # type: ignore[arg-type]
            font.setWeight(font.Weight.DemiBold if selected else font.Weight.Medium)
            painter.setFont(font)
            painter.setPen(QColor(str(t["side_text"])))
            badge = self._paint_count(painter, row, index.data(COUNT_ROLE), selected, t)
            painter.setFont(font)
            painter.setPen(QColor(str(t["side_text"])))
            text_rect = QRectF(row.left() + 14 + size + 12, row.top(), row.width() - 14 - size - 12 - 8 - badge, row.height())
            text = painter.fontMetrics().elidedText(str(index.data(Qt.DisplayRole) or ""), Qt.ElideRight, int(text_rect.width()))
            painter.drawText(text_rect, int(Qt.AlignVCenter | Qt.AlignLeft), text)
        painter.restore()

    @staticmethod
    def _paint_count(painter: QPainter, row: QRectF, count, selected: bool, t: Tokens) -> float:
        """The live count at the right end of the row; returns the width it uses. Nothing is painted while the count is unknown."""
        if type(count) is not int:
            return 0.0
        font = figures(painter.font())
        font.setPointSizeF(float(t["font_caption"]))  # type: ignore[arg-type]
        painter.setFont(font)
        text = f"{count:,}"
        width = max(26.0, painter.fontMetrics().horizontalAdvance(text) + 14.0)
        pill = QRectF(row.right() - width - 8, row.center().y() - 10, width, 20)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(str(t["side_bg" if selected else "side_active"])))
        painter.drawRoundedRect(pill, 10, 10)
        painter.setPen(QColor(str(t["side_text"])))
        painter.drawText(pill, int(Qt.AlignCenter), text)
        return width + 8


class Sidebar(QListWidget):
    """The navigation list. Item text is the section title (unchanged); icons are painted by the delegate."""

    chosen = Signal(int)                                  # a row was clicked or activated, also when it already was the current one

    def __init__(self, tokens_provider: Callable[[], Tokens], parent: QWidget | None = None, *, name: str = "sidebar",
                 accessible_name: str = "Main navigation"):
        super().__init__(parent)
        self.setObjectName(name)
        self.setAccessibleName(accessible_name)
        self._delegate = NavDelegate(tokens_provider, self)
        self.setItemDelegate(self._delegate)
        self.setMouseTracking(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.ElideRight)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.itemClicked.connect(lambda item: self.chosen.emit(self.row(item)))
        self.itemActivated.connect(lambda item: self.chosen.emit(self.row(item)))
        self.set_rail(False)

    @property
    def rail(self) -> bool:
        return self._delegate.rail

    def add_section(self, title: str, section_key: str) -> QListWidgetItem:
        item = QListWidgetItem(title)
        item.setData(ICON_ROLE, icon_for_section(section_key))
        item.setToolTip(title)
        item.setSizeHint(QSize(RAIL_WIDTH if self.rail else SIDEBAR_WIDTH, NavDelegate.ROW_HEIGHT))
        self.addItem(item)
        self.setFixedHeight(self.count() * NavDelegate.ROW_HEIGHT + 2)
        return item

    def set_count(self, row: int, count: int | None) -> None:
        item = self.item(row)
        item.setData(COUNT_ROLE, count)
        item.setToolTip(item.text() if count is None else f"{item.text()}: {count:,}")

    def set_rail(self, rail: bool) -> None:
        self._delegate.rail = bool(rail)
        width = RAIL_WIDTH if rail else SIDEBAR_WIDTH
        self.setFixedWidth(width)
        for i in range(self.count()):
            self.item(i).setSizeHint(QSize(width, NavDelegate.ROW_HEIGHT))
        self.viewport().update()


class BrandMark(QWidget, Themed):
    """The application mark: four tiles on an accent square."""

    def __init__(self, tokens: Tokens, size: int = 34, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setFixedSize(size, size)
        self.setAccessibleName(BRAND_NAME)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(str(self.tokens["button_primary_bg"])))
        p.drawRoundedRect(QRectF(self.rect()), 9, 9)
        side = self.width() * 0.58
        draw_icon(p, "dashboard", QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side), str(self.tokens["button_primary_fg"]), 2.0)
        p.end()

    def _restyle(self) -> None:
        self.update()


class NavPanel(QFrame, Themed):
    """The dark navigation column: brand, main navigation, the shortcuts to the four operations and a button that narrows it to icons."""

    collapse_clicked = Signal()

    def __init__(self, sidebar: Sidebar, tokens: Tokens, parent: QWidget | None = None, operations: Sidebar | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("NavPanel")
        self.sidebar, self.operations = sidebar, operations
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 15, 0, 12)
        col.setSpacing(8)
        brand = QHBoxLayout()
        brand.setSpacing(11)
        self.brand_icon = BrandMark(tokens)
        self.brand_label = QLabel(BRAND_NAME)
        self.brand_label.setObjectName("nav_brand")
        self.brand_label.setTextFormat(Qt.PlainText)
        self.brand_label.setWordWrap(True)
        brand.addWidget(self.brand_icon, 0, Qt.AlignVCenter)
        brand.addWidget(self.brand_label, 1)
        self._brand_row = brand
        col.addLayout(brand)
        col.addSpacing(10)
        col.addWidget(sidebar)
        self.caption: QLabel | None = None
        if operations is not None:
            col.addSpacing(4)
            self.line = QFrame()
            self.line.setObjectName("nav_line")
            self.line.setFixedHeight(1)
            line_row = QHBoxLayout()
            line_row.setContentsMargins(16, 0, 16, 0)
            line_row.addWidget(self.line)
            col.addLayout(line_row)
            self.caption = QLabel("Operations")
            self.caption.setObjectName("nav_caption")
            self.caption.setTextFormat(Qt.PlainText)
            self.caption.setContentsMargins(22, 6, 0, 0)
            col.addWidget(self.caption)
            col.addWidget(operations)
        col.addStretch(1)
        self.collapse_button = QPushButton()
        self.collapse_button.setObjectName("nav_collapse")
        self.collapse_button.setCursor(Qt.PointingHandCursor)
        self.collapse_button.clicked.connect(self.collapse_clicked)
        foot = QHBoxLayout()
        foot.setContentsMargins(8, 0, 8, 0)
        foot.addWidget(self.collapse_button)
        col.addLayout(foot)
        self._slide = motion.Tween(lambda v: self.setFixedWidth(round(v)), _px(tokens, "motion_normal"), value=SIDEBAR_WIDTH, parent=self)
        self.set_rail(False)

    def set_rail(self, rail: bool, animated: bool = False) -> None:
        self.sidebar.set_rail(rail)
        if self.operations is not None:
            self.operations.set_rail(rail)
            self.caption.setVisible(not rail)
        self.brand_label.setVisible(not rail)
        self._brand_row.setContentsMargins(18 if not rail else (RAIL_WIDTH - 34) // 2, 0, 8 if not rail else 0, 0)
        self.collapse_button.setText("" if rail else "Collapse menu")
        self.collapse_button.setAccessibleName("Expand menu" if rail else "Collapse menu")
        self.collapse_button.setToolTip("Expand menu" if rail else "Collapse menu to icons")
        width = RAIL_WIDTH if rail else SIDEBAR_WIDTH
        self._slide.to(width) if animated else self._slide.jump(width)
        self._restyle()

    def _restyle(self) -> None:
        self.collapse_button.setIcon(themed_icon("panel", self.tokens, "side_muted", 18))


# ---- header ----------------------------------------------------------------------------------------------------------------------------
class IdentityLabel(ElidedLabel):
    """Who is signed in, on two lines: the name, then role and department. ``text()`` stays the full 'name  |  role  |  department'."""

    SEPARATOR = "  |  "

    def __init__(self, text: str, tokens: Tokens, parent: QWidget | None = None):
        super().__init__(text, parent)
        self._tokens = tokens
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)

    def set_tokens(self, tokens: Tokens) -> None:
        self._tokens = tokens
        self.updateGeometry()
        self.update()

    def _lines(self) -> list[tuple[str, QFont, str]]:
        name, _, rest = self.text().partition(self.SEPARATOR)
        strong, small = QFont(self.font()), QFont(self.font())
        strong.setPointSizeF(float(self._tokens["font_body"]))  # type: ignore[arg-type]
        strong.setWeight(QFont.DemiBold)
        small.setPointSizeF(float(self._tokens["font_caption"]))  # type: ignore[arg-type]
        return [(name, strong, "text"), (rest.replace(self.SEPARATOR, "  ·  "), small, "text_muted")]

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(max(QFontMetrics(font).horizontalAdvance(text) for text, font, _ in self._lines()) + 3, 40)

    def is_elided(self) -> bool:
        return any(QFontMetrics(font).horizontalAdvance(text) > self.width() for text, font, _ in self._lines())

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        y = self.height() / 2 - 18
        for text, font, role in self._lines():
            p.setFont(font)
            p.setPen(QColor(str(self._tokens[role])))
            p.drawText(QRectF(0, y, self.width(), 18), int(Qt.AlignVCenter | Qt.AlignLeft),
                       QFontMetrics(font).elidedText(text, Qt.ElideRight, self.width()))
            y += 18
        p.end()


class Avatar(QWidget, Themed):
    """A circle with the first letter of the user name."""

    def __init__(self, name: str, tokens: Tokens, size: int = 36, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self._letter = (name.strip()[:1] or "?").upper()
        self.setFixedSize(size, size)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(str(self.tokens["accent_soft"])))
        p.drawEllipse(QRectF(self.rect()))
        font = QFont(self.font())
        font.setPointSizeF(float(self.tokens["font_subtitle"]))  # type: ignore[arg-type]
        font.setWeight(QFont.DemiBold)
        p.setFont(font)
        p.setPen(QColor(str(self.tokens["accent"])))
        p.drawText(self.rect(), int(Qt.AlignCenter), self._letter)
        p.end()

    def _restyle(self) -> None:
        self.update()


class HeaderBar(QFrame, Themed):
    """Section title, theme selector, the signed-in user (cut with an ellipsis when narrow) and the Log out button."""

    HEIGHT = 64

    def __init__(self, tokens: Tokens, identity_text: str, current_theme: str = "light", parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("Header")
        self.setFixedHeight(self.HEIGHT)
        row = QHBoxLayout(self)
        row.setContentsMargins(PAGE_PADDING, 0, PAGE_PADDING, 0)
        row.setSpacing(10)
        self.title_label = QLabel("")
        self.title_label.setObjectName("header_title")
        self.title_label.setTextFormat(Qt.PlainText)
        self.identity = IdentityLabel(identity_text, tokens, self)
        self.identity.setObjectName("identity_header")
        self.identity.setAccessibleName("Signed in as")
        self.avatar = Avatar(identity_text, tokens, parent=self)
        self.theme_selector = SegmentedControl(THEME_OPTIONS, tokens, current_theme, icons=THEME_ICONS)
        self.theme_selector.setAccessibleName("Colour theme")
        self.theme_selector.setFixedHeight(_px(tokens, "control_height") + 2)
        self.divider = QFrame(self)
        self.divider.setObjectName("header_divider")
        self.divider.setFixedSize(1, 28)
        self.logout_button = QPushButton("Log out")
        self.logout_button.setObjectName("logout_button")
        self.logout_button.setMinimumHeight(_px(tokens, "control_height_sm"))
        self.logout_button.setAccessibleName("Log out")
        self.logout_button.setCursor(Qt.PointingHandCursor)
        row.addWidget(self.title_label, 0)
        row.addStretch(1)
        row.addWidget(self.theme_selector, 0)
        row.addSpacing(6)
        row.addWidget(self.divider, 0)
        row.addSpacing(6)
        row.addWidget(self.avatar, 0)
        row.addWidget(self.identity, 0)
        row.addSpacing(6)
        row.addWidget(self.logout_button, 0)
        self.title_label.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
        self._restyle()

    def set_title(self, text: str) -> None:
        self.title_label.setText(text)
        self.title_label.setAccessibleName(f"Section: {text}")

    def _restyle(self) -> None:
        t = self.tokens
        self.setStyleSheet(f"QFrame#Header {{ background: {t['surface']}; border: none; border-bottom: {t['border_width']}px solid {t['border']}; }} "
                           f"QFrame#header_divider {{ background: {t['border']}; border: none; }}")
        self.title_label.setStyleSheet(f"color: {t['text']}; font-size: {t['font_subtitle']}pt; font-weight: {t['weight_semibold']}; "
                                       "background: transparent; border: none;")
        self.identity.set_tokens(t)
        self.logout_button.setIcon(themed_icon("logout", t, "text_secondary", 16))
