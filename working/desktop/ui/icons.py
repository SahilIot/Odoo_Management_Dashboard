
from __future__ import annotations

import math
from typing import Callable, Mapping

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

GRID = 24.0
DEFAULT_STROKE = 1.7
MIN_SIZE, MAX_SIZE = 8, 128

_P = QPointF


def _rr(p: QPainter, x, y, w, h, r=2.0):
    p.drawRoundedRect(QRectF(x, y, w, h), r, r)


def _filled_dot(p: QPainter, x, y, r=1.1):
    color = p.pen().color()
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    p.drawEllipse(_P(x, y), r, r)
    p.restore()


def _polyline(p: QPainter, *coords):
    p.drawPolyline([_P(coords[i], coords[i + 1]) for i in range(0, len(coords), 2)])


def _line(p: QPainter, x1, y1, x2, y2):
    p.drawLine(_P(x1, y1), _P(x2, y2))


def _circle(p: QPainter, x, y, r):
    p.drawEllipse(_P(x, y), r, r)


# ---- the icons -----------------------------------------------------------------------------------------------------------------------
def _dashboard(p):
    _rr(p, 3, 3, 7.5, 7.5); _rr(p, 13.5, 3, 7.5, 7.5); _rr(p, 3, 13.5, 7.5, 7.5); _rr(p, 13.5, 13.5, 7.5, 7.5)


def _purchase(p):
    _rr(p, 4, 8, 16, 12.5, 2.5)
    path = QPainterPath(); path.moveTo(8.5, 8); path.arcTo(QRectF(8.5, 3, 7, 10), 180, -180); p.drawPath(path)


def _supplier(p):
    _rr(p, 2.5, 7, 11.5, 9.5, 1.5); _polyline(p, 14, 10, 18, 10, 21.5, 13, 21.5, 16.5, 14, 16.5)
    _circle(p, 7, 18.5, 1.9); _circle(p, 17.5, 18.5, 1.9)


def _follow_up(p):
    _circle(p, 12, 12, 8.5); _polyline(p, 12, 7, 12, 12, 15.5, 14)


def _search(p):
    _circle(p, 10.5, 10.5, 6); _line(p, 15, 15, 20.5, 20.5)


def _refresh(p):
    path = QPainterPath(); path.arcMoveTo(QRectF(5, 5, 14, 14), 40); path.arcTo(QRectF(5, 5, 14, 14), 40, 290); p.drawPath(path)
    _polyline(p, 17.5, 2.8, 18.8, 7.2, 14.4, 8.2)


def _calendar(p):
    _rr(p, 4, 5.5, 16, 14.5, 2.5); _line(p, 4, 10, 20, 10); _line(p, 8.5, 3.5, 8.5, 7.5); _line(p, 15.5, 3.5, 15.5, 7.5)


def _warning(p):
    path = QPainterPath(); path.moveTo(12, 4); path.lineTo(21, 19.5); path.lineTo(3, 19.5); path.closeSubpath(); p.drawPath(path)
    _line(p, 12, 10, 12, 14); _filled_dot(p, 12, 16.9)


def _success(p):
    _circle(p, 12, 12, 8.5); _polyline(p, 8, 12.3, 11, 15.2, 16, 9.3)


def _info(p):
    _circle(p, 12, 12, 8.5); _line(p, 12, 11, 12, 16.5); _filled_dot(p, 12, 7.9)


def _filter(p):
    _polyline(p, 3.5, 5.5, 20.5, 5.5, 14, 13.5, 14, 19.5, 10, 17.5, 10, 13.5, 3.5, 5.5)


def _settings(p):
    for y, x in ((7, 15), (12, 8), (17, 14)):
        _line(p, 3.5, y, 20.5, y); _circle(p, x, y, 2.2)


def _user(p):
    _circle(p, 12, 8.5, 3.8)
    path = QPainterPath(); path.moveTo(4.5, 20); path.cubicTo(4.5, 13, 19.5, 13, 19.5, 20); p.drawPath(path)


def _users(p):
    _circle(p, 9, 8, 3.4)
    path = QPainterPath(); path.moveTo(3, 19.5); path.cubicTo(3, 13.5, 15, 13.5, 15, 19.5); p.drawPath(path)
    _circle(p, 17, 9, 2.6); _polyline(p, 18, 14.2, 21, 17.5)


def _chevron_right(p):
    _polyline(p, 9, 5.5, 15.5, 12, 9, 18.5)


def _chevron_left(p):
    _polyline(p, 15, 5.5, 8.5, 12, 15, 18.5)


def _chevron_down(p):
    _polyline(p, 5.5, 9, 12, 15.5, 18.5, 9)


def _chevron_up(p):
    _polyline(p, 5.5, 15, 12, 8.5, 18.5, 15)


def _check(p):
    _polyline(p, 5, 12.5, 10, 17.5, 19, 7)


def _close(p):
    _line(p, 6, 6, 18, 18); _line(p, 18, 6, 6, 18)


def _sun(p):
    _circle(p, 12, 12, 4)
    for i in range(8):
        a = i * math.pi / 4
        _line(p, 12 + 7 * math.cos(a), 12 + 7 * math.sin(a), 12 + 9.5 * math.cos(a), 12 + 9.5 * math.sin(a))


def _moon(p):
    path = QPainterPath(); path.moveTo(19.5, 14.5); path.cubicTo(11.5, 18.5, 5, 10.5, 9.5, 4.5)
    path.cubicTo(3, 6, 2.5, 16, 10, 20.5); path.cubicTo(14, 21.5, 18.5, 19, 19.5, 14.5); p.drawPath(path)


def _system(p):
    _circle(p, 12, 12, 8.5)
    path = QPainterPath(); path.moveTo(12, 3.5); path.arcTo(QRectF(3.5, 3.5, 17, 17), 90, 180); path.closeSubpath()
    p.save(); p.setBrush(p.pen().color()); p.drawPath(path); p.restore()


def _project(p):
    _rr(p, 4, 4, 4.5, 16, 1.5); _rr(p, 10, 4, 4.5, 10, 1.5); _rr(p, 16, 4, 4.5, 13, 1.5)


def _maintenance(p):
    _circle(p, 16, 8, 3.6); _line(p, 13.4, 10.6, 5, 19); _line(p, 5, 19, 6.5, 20.5)


def _quality(p):
    _circle(p, 12, 12, 8.5); _polyline(p, 8, 12.3, 11, 15.2, 16, 9.3)


def _helpdesk(p):
    _circle(p, 12, 12, 8.5); _circle(p, 12, 12, 3.4); _line(p, 6, 6, 9.6, 9.6); _line(p, 18, 18, 14.4, 14.4)


def _inventory(p):
    _rr(p, 3.5, 8, 17, 12.5, 1.5); _polyline(p, 3.5, 8, 12, 3.5, 20.5, 8); _polyline(p, 12, 3.5, 12, 20.5)


def _receipt(p):
    _rr(p, 5, 3.5, 14, 17, 1.5); _line(p, 8.5, 8, 15.5, 8); _line(p, 8.5, 11.5, 15.5, 11.5); _polyline(p, 9.5, 15, 12, 17.5, 14.5, 15)


def _departments(p):
    _rr(p, 4, 3.5, 11, 17, 1.5); _rr(p, 15, 10, 5, 10.5, 1.5)
    for y in (8, 12, 16):
        _filled_dot(p, 7.5, y, 0.8); _filled_dot(p, 11.5, y, 0.8)


def _truck(p):
    _polyline(p, 14, 16.5, 9.4, 16.5); _polyline(p, 5, 16.5, 2.8, 16.5, 2.8, 5.8, 14, 5.8, 14, 16.5)
    _polyline(p, 14, 9.3, 18, 9.3, 21.2, 12.8, 21.2, 16.5, 19.6, 16.5); _circle(p, 7.2, 17, 2.1); _circle(p, 17.3, 17, 2.1)


def _alert_shield(p):
    path = QPainterPath(); path.moveTo(12, 3.2); path.lineTo(19.5, 6); path.lineTo(19.5, 11.5)
    path.cubicTo(19.5, 16.3, 16.3, 19.4, 12, 20.9); path.cubicTo(7.7, 19.4, 4.5, 16.3, 4.5, 11.5); path.lineTo(4.5, 6); path.closeSubpath(); p.drawPath(path)
    _line(p, 12, 8.2, 12, 12.4); _filled_dot(p, 12, 15.6)


def _external(p):
    _polyline(p, 13.5, 4.5, 19.5, 4.5, 19.5, 10.5); _line(p, 19.5, 4.5, 11.5, 12.5)
    _polyline(p, 10, 5.5, 4.5, 5.5, 4.5, 19.5, 18.5, 19.5, 18.5, 14)


def _logout(p):
    _polyline(p, 10, 4, 4.5, 4, 4.5, 20, 10, 20); _line(p, 9.5, 12, 20, 12); _polyline(p, 16, 8, 20, 12, 16, 16)


def _panel(p):
    _rr(p, 3.5, 4.5, 17, 15, 2.5); _line(p, 9.5, 4.5, 9.5, 19.5)


_DRAWERS: dict[str, Callable[[QPainter], None]] = {
    "dashboard": _dashboard, "purchase": _purchase, "supplier": _supplier, "follow_up": _follow_up, "search": _search,
    "refresh": _refresh, "calendar": _calendar, "warning": _warning, "success": _success, "info": _info, "filter": _filter,
    "settings": _settings, "user": _user, "chevron": _chevron_right, "chevron_right": _chevron_right, "chevron_left": _chevron_left,
    "chevron_down": _chevron_down, "chevron_up": _chevron_up, "check": _check, "close": _close, "sun": _sun, "moon": _moon,
    "system": _system, "project": _project, "maintenance": _maintenance, "quality": _quality, "helpdesk": _helpdesk,
    "users": _users, "departments": _departments, "inventory": _inventory, "receipt": _receipt,
    "truck": _truck, "alert_shield": _alert_shield, "external": _external, "logout": _logout, "panel": _panel,
}
ICON_NAMES: tuple[str, ...] = tuple(_DRAWERS)


def _check_color(color) -> QColor:
    c = QColor(color) if isinstance(color, str) else QColor()
    if not c.isValid():
        raise ValueError(f"invalid icon colour {color!r}")
    return c


def draw_icon(painter: QPainter, name: str, rect: QRectF, color: str, stroke: float = DEFAULT_STROKE) -> None:
    """Draw one icon into ``rect`` (any size; it is scaled from the 24 x 24 design grid and kept square, centred)."""
    if name not in _DRAWERS:
        raise ValueError(f"unknown icon {name!r}; expected one of {ICON_NAMES}")
    if not stroke > 0:
        raise ValueError("stroke must be positive")
    qcolor = _check_color(color)
    side = min(rect.width(), rect.height())
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.translate(rect.center().x() - side / 2, rect.center().y() - side / 2)
    painter.scale(side / GRID, side / GRID)
    painter.setPen(QPen(qcolor, stroke, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.setBrush(Qt.NoBrush)
    _DRAWERS[name](painter)
    painter.restore()


def icon_pixmap(name: str, color: str, size: int = 18, device_pixel_ratio: float = 2.0, stroke: float = DEFAULT_STROKE) -> QPixmap:
    """A transparent ``size`` x ``size`` (logical pixels) pixmap with the icon in one colour."""
    if not isinstance(size, int) or isinstance(size, bool) or not MIN_SIZE <= size <= MAX_SIZE:
        raise ValueError(f"icon size must be an integer from {MIN_SIZE} to {MAX_SIZE}")
    if not device_pixel_ratio >= 1:
        raise ValueError("device_pixel_ratio must be at least 1")
    pm = QPixmap(int(size * device_pixel_ratio), int(size * device_pixel_ratio))
    pm.setDevicePixelRatio(device_pixel_ratio)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    try:
        draw_icon(p, name, QRectF(0, 0, size, size), color, stroke)
    finally:
        p.end()
    return pm


def themed_icon(name: str, tokens: Mapping[str, object], role: str = "text_secondary", size: int = 18) -> QIcon:
    """A QIcon coloured from ``tokens[role]``; its disabled mode uses ``tokens["disabled_fg"]``."""
    icon = QIcon()
    icon.addPixmap(icon_pixmap(name, str(tokens[role]), size), QIcon.Normal)
    icon.addPixmap(icon_pixmap(name, str(tokens["disabled_fg"]), size), QIcon.Disabled)
    return icon


class IconProvider:
    """One consistent way for components to request icons for a theme."""

    def __init__(self, tokens: Mapping[str, object]):
        self.tokens = tokens

    def set_tokens(self, tokens: Mapping[str, object]) -> None:
        self.tokens = tokens

    def pixmap(self, name: str, role: str = "text_secondary", size: int = 18) -> QPixmap:
        return icon_pixmap(name, str(self.tokens[role]), size)

    def icon(self, name: str, role: str = "text_secondary", size: int = 18) -> QIcon:
        return themed_icon(name, self.tokens, role, size)
