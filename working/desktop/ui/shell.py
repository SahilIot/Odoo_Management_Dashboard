"""Application shell parts (Stage 7B.1b): sidebar with painted icons, header bar, an eliding label and the shell stylesheet rules.

The sidebar is still a ``QListWidget`` whose item text is exactly the section title; icons are painted by a delegate from theme tokens,
so item text, selection and keyboard behaviour are the ones Qt provides. Nothing here talks to the API or stores anything.
"""
from __future__ import annotations

from string import Template
from typing import Callable, Mapping

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
                               QSizePolicy, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

from desktop.ui.icons import icon_pixmap
from desktop.ui.responsive import RAIL_WIDTH, SIDEBAR_WIDTH
from desktop.ui.widgets import SegmentedControl, Themed, _IconLabel

Tokens = Mapping[str, object]
BRAND_NAME = "Odoo Management Dashboard"
ICON_ROLE = Qt.UserRole + 1
SECTION_ICONS = {"dashboard": "dashboard", "inventory": "inventory", "dept:PURCHASE": "purchase", "users": "users", "departments": "departments",
                 "dept:PROJECT": "project", "dept:MAINTENANCE": "maintenance", "dept:QUALITY": "quality", "dept:HELPDESK": "helpdesk"}
THEME_OPTIONS = (("light", "Light"), ("dark", "Dark"))


def icon_for_section(key: str) -> str:
    return SECTION_ICONS.get(key, "chevron_right")


def _px(tokens: Tokens, key: str) -> int:
    return int(tokens[key])  # type: ignore[arg-type]


# ---- stylesheet rules the generic builder does not have ------------------------------------------------------------------------------
_SHELL_QSS = Template("""
QWidget#login_root, QWidget#shell_root { background: ${bg}; }
QFrame#NavPanel { background: ${side_bg}; border: none; }
QListWidget#sidebar { background: ${side_bg}; border: none; outline: 0; }
QLabel#nav_brand { color: ${side_text}; background: transparent; font-size: ${font_caption}pt; font-weight: ${weight_semibold}; }
QLabel#page_title { font-size: ${font_title}pt; font-weight: ${weight_semibold}; color: ${text}; }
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
            text_rect = QRectF(row.left() + 14 + size + 12, row.top(), row.width() - 14 - size - 12 - 8, row.height())
            text = painter.fontMetrics().elidedText(str(index.data(Qt.DisplayRole) or ""), Qt.ElideRight, int(text_rect.width()))
            painter.drawText(text_rect, int(Qt.AlignVCenter | Qt.AlignLeft), text)
        painter.restore()


class Sidebar(QListWidget):
    """The navigation list. Item text is the section title (unchanged); icons are painted by the delegate."""

    def __init__(self, tokens_provider: Callable[[], Tokens], parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("sidebar")
        self.setAccessibleName("Main navigation")
        self._delegate = NavDelegate(tokens_provider, self)
        self.setItemDelegate(self._delegate)
        self.setMouseTracking(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.ElideRight)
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
        return item

    def set_rail(self, rail: bool) -> None:
        self._delegate.rail = bool(rail)
        width = RAIL_WIDTH if rail else SIDEBAR_WIDTH
        self.setFixedWidth(width)
        for i in range(self.count()):
            self.item(i).setSizeHint(QSize(width, NavDelegate.ROW_HEIGHT))
        self.viewport().update()


class NavPanel(QFrame):
    """The dark navigation column: brand mark (name hidden in rail mode) above the sidebar."""

    def __init__(self, sidebar: Sidebar, tokens: Tokens, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("NavPanel")
        self.sidebar = sidebar
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 12, 0, 12)
        col.setSpacing(8)
        brand = QHBoxLayout()
        brand.setContentsMargins(20, 0, 8, 0)
        brand.setSpacing(10)
        self.brand_icon = _IconLabel("dashboard", "side_accent", 24, tokens)
        self.brand_label = QLabel(BRAND_NAME)
        self.brand_label.setObjectName("nav_brand")
        self.brand_label.setTextFormat(Qt.PlainText)
        self.brand_label.setWordWrap(True)
        brand.addWidget(self.brand_icon, 0, Qt.AlignVCenter)
        brand.addWidget(self.brand_label, 1)
        self._brand_row = brand
        col.addLayout(brand)
        col.addWidget(sidebar, 1)
        self.setFixedWidth(SIDEBAR_WIDTH)

    def set_rail(self, rail: bool) -> None:
        self.sidebar.set_rail(rail)
        self.brand_label.setVisible(not rail)
        self._brand_row.setContentsMargins(20 if not rail else (RAIL_WIDTH - 24) // 2, 0, 8 if not rail else 0, 0)
        self.setFixedWidth(RAIL_WIDTH if rail else SIDEBAR_WIDTH)


# ---- header ----------------------------------------------------------------------------------------------------------------------------
class HeaderBar(QFrame, Themed):
    """Section title, identity (elided when narrow), theme selector and the Log out button."""

    HEIGHT = 56

    def __init__(self, tokens: Tokens, identity_text: str, current_theme: str = "light", parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("Header")
        self.setFixedHeight(self.HEIGHT)
        row = QHBoxLayout(self)
        row.setContentsMargins(20, 0, 20, 0)
        row.setSpacing(12)
        self.title_label = QLabel("")
        self.title_label.setObjectName("header_title")
        self.title_label.setTextFormat(Qt.PlainText)
        self.user_icon = _IconLabel("user", "text_secondary", 18, tokens)
        self.identity = ElidedLabel(identity_text)
        self.identity.setObjectName("identity_header")
        self.identity.setAccessibleName("Signed in as")
        self.theme_selector = SegmentedControl(THEME_OPTIONS, tokens, current_theme)
        self.theme_selector.setAccessibleName("Colour theme")
        self.theme_selector.setFixedHeight(_px(tokens, "control_height"))
        self.logout_button = QPushButton("Log out")
        self.logout_button.setObjectName("logout_button")
        self.logout_button.setMinimumHeight(_px(tokens, "control_height_sm"))
        self.logout_button.setAccessibleName("Log out")
        row.addWidget(self.title_label, 0)
        row.addWidget(self.identity, 1)
        row.addWidget(self.user_icon, 0)
        row.addWidget(self.theme_selector, 0)
        row.addWidget(self.logout_button, 0)
        self.title_label.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
        self._restyle()

    def set_title(self, text: str) -> None:
        self.title_label.setText(text)
        self.title_label.setAccessibleName(f"Section: {text}")

    def _restyle(self) -> None:
        t = self.tokens
        self.setStyleSheet(f"QFrame#Header {{ background: {t['surface']}; border: none; border-bottom: {t['border_width']}px solid {t['border']}; }}")
        self.title_label.setStyleSheet(f"color: {t['text']}; font-size: {t['font_subtitle']}pt; font-weight: {t['weight_semibold']}; "
                                       "background: transparent; border: none;")
        self.identity.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent; border: none;")
