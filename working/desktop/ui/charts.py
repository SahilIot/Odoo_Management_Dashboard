"""Small custom-painted charts (Stage 7B.1a): MiniBar, MiniColumns, HBarList, ColumnChart and SupplierShareBar.

Honesty rules, enforced in one place (:func:`clean_value`):
* a chart draws exactly the numbers it is given and never estimates, smooths, rounds away or fills in anything;
* a value that is not a plain finite number >= 0 (text, ``None``, ``bool``, NaN, infinity, a negative) is *invalid*: it is drawn with
  zero length, labelled with a dash, counted in ``invalid_count`` and mentioned in the text summary. The caller's data is kept
  unchanged and is returned as given by ``data()``;
* labels and tooltips show the given value; a share bar's percentages are only each valid value's part of the valid values given;
* no purchasing logic and no data access live here: data arrives through constructors and setters.

Colours come from the theme tokens: ``role`` is a semantic state name (``normal``, ``warning``, ``overdue``, ``info``, ``neutral``),
``accent`` or another colour key of the token mapping. An unknown role is an error. Every chart has ``summary()`` (also its
accessible description) and ``tooltip_at(point)`` for hover text.
"""
from __future__ import annotations

import math
from decimal import Decimal
from typing import Callable, Mapping, Sequence

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

Tokens = Mapping[str, object]
EMPTY_VALUE = "—"
SHARE_ROLES = ("accent", "info", "normal", "warning", "neutral", "overdue")


def clean_value(value: object) -> float | None:
    """The value as a float if it is a finite number >= 0, otherwise ``None`` (invalid). Text is never coerced."""
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        try:
            value = float(value)
        except (OverflowError, ValueError):
            return None
    if not isinstance(value, (int, float)):
        return None
    f = float(value)
    if math.isnan(f) or math.isinf(f) or f < 0:
        return None
    return f


def format_number(value: float) -> str:
    return f"{int(value):,}" if float(value).is_integer() else f"{value:,.2f}"


def _resolve(tokens: Tokens, role: str) -> QColor:
    v = tokens.get(role) if isinstance(role, str) else None
    if not isinstance(v, str) or not v.startswith("#"):
        raise ValueError(f"unknown colour role {role!r}")
    return QColor(v)


class ChartBase(QWidget):
    """Shared plumbing: tokens, cleaned values, summary, tooltips."""

    kind = "chart"

    def __init__(self, tokens: Tokens, parent: QWidget | None = None):
        super().__init__(parent)
        self.tokens = tokens
        self._raw: list[tuple] = []
        self._values: list[float | None] = []
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    # -- theme / data ------------------------------------------------------------------------------------------------------------
    def set_tokens(self, tokens: Tokens) -> None:
        for role in self._roles():
            _resolve(tokens, role)
        self.tokens = tokens
        self.update()

    def _roles(self) -> list[str]:
        return []

    def data(self) -> list[tuple]:
        """The data exactly as the caller gave it."""
        return list(self._raw)

    def values(self) -> list[float | None]:
        """Cleaned values (``None`` for invalid ones), in order."""
        return list(self._values)

    @property
    def invalid_count(self) -> int:
        return sum(v is None for v in self._values)

    def _refresh(self) -> None:
        text = self.summary()
        self.setAccessibleName(text)
        self.setAccessibleDescription(text)
        self.updateGeometry()
        self.update()

    def summary(self) -> str:  # pragma: no cover - overridden
        return ""

    def _suffix(self) -> str:
        n = self.invalid_count
        return f" {n} value{'s' if n != 1 else ''} not available." if n else ""

    # -- drawing helpers ---------------------------------------------------------------------------------------------------------
    def _font(self):
        f = self.font()
        f.setPointSizeF(float(self.tokens["font_caption"]))  # type: ignore[arg-type]
        return f

    def _metrics(self) -> QFontMetrics:
        return QFontMetrics(self._font())

    def _color(self, role: str) -> QColor:
        return _resolve(self.tokens, role)

    def _text_color(self, key: str = "text_secondary") -> QColor:
        return QColor(str(self.tokens[key]))

    def _fmt(self, index: int) -> str:
        v = self._values[index]
        return EMPTY_VALUE if v is None else (self._formatter(v) if getattr(self, "_formatter", None) else format_number(v))

    # -- tooltips ----------------------------------------------------------------------------------------------------------------
    def _hits(self) -> list[tuple[QRectF, str]]:  # pragma: no cover - overridden
        return []

    def tooltip_at(self, pos: QPoint | QPointF) -> str | None:
        p = QPointF(pos)
        for rect, text in self._hits():
            if rect.contains(p):
                return text
        return None

    def event(self, e) -> bool:  # noqa: N802
        if e.type() == QEvent.ToolTip:
            text = self.tooltip_at(e.pos())
            if text:
                QToolTip.showText(e.globalPos(), text, self)
            else:
                QToolTip.hideText()
                e.ignore()
            return True
        return super().event(e)

    def _painter(self) -> QPainter:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setFont(self._font())
        return p

    def _paint_empty(self, p: QPainter, text: str = "No data") -> None:
        p.setPen(self._text_color("text_muted"))
        p.drawText(QRectF(self.rect()), Qt.AlignCenter, text)


def _normalise(items: Sequence, default_role: str) -> list[tuple[str, object, str]]:
    out = []
    for it in items or ():
        label, value = it[0], it[1]
        role = it[2] if len(it) > 2 and it[2] else default_role
        out.append((str(label), value, role))
    return out


def _bar_rect(track: QRectF, fraction: float) -> QRectF:
    return QRectF(track.left(), track.top(), track.width() * max(0.0, min(1.0, fraction)), track.height())


# ---- MiniBar ------------------------------------------------------------------------------------------------------------------------
class MiniBar(ChartBase):
    """One thin bar showing ``value`` against ``maximum`` (for example inside a KPI card)."""

    kind = "mini bar"

    def __init__(self, tokens: Tokens, value: object = 0, maximum: object = 1, role: str = "accent", label: str = "",
                 parent: QWidget | None = None):
        super().__init__(tokens, parent)
        self.setFixedHeight(int(tokens["chart_bar_height"]) - 2)  # type: ignore[arg-type]
        self.set_data(value, maximum, role, label)

    def _roles(self) -> list[str]:
        return [self._role]

    def set_data(self, value: object, maximum: object, role: str | None = None, label: str | None = None) -> None:
        role = role or getattr(self, "_role", "accent")
        _resolve(self.tokens, role)
        self._role = role
        self._label = label if label is not None else getattr(self, "_label", "")
        self._raw = [(value, maximum)]
        self._values = [clean_value(value)]
        self._max = clean_value(maximum)
        self._refresh()

    def fraction(self) -> float:
        """Share of the bar that is filled, 0.0 to 1.0 (0.0 when the value or the maximum is invalid or the maximum is zero)."""
        v, m = self._values[0], self._max
        if v is None or m is None or m <= 0:
            return 0.0
        return min(1.0, v / m)

    def summary(self) -> str:
        v, m = self._values[0], self._max
        what = self._label or "Value"
        if v is None or m is None:
            return f"{what}: not available."
        return f"{what}: {format_number(v)} of {format_number(m)}."

    def _hits(self):
        return [(QRectF(self.rect()), self.summary())]

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(120, self.height())

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = self._painter()
        r = QRectF(self.rect())
        p.setPen(Qt.NoPen)
        p.setBrush(self._text_color("track"))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        f = self.fraction()
        if f > 0:
            p.setBrush(self._color(self._role))
            p.drawRoundedRect(QRectF(r.left(), r.top(), max(r.height(), r.width() * f), r.height()), r.height() / 2, r.height() / 2)
        p.end()


# ---- MiniColumns --------------------------------------------------------------------------------------------------------------------
class MiniColumns(ChartBase):
    """A tiny column strip without axes or text, for a trend inside a KPI card."""

    kind = "mini columns"

    def __init__(self, tokens: Tokens, values: Sequence = (), role: str = "accent", labels: Sequence[str] | None = None,
                 parent: QWidget | None = None):
        super().__init__(tokens, parent)
        self.setFixedHeight(32)
        self.set_data(values, role, labels)

    def _roles(self) -> list[str]:
        return [self._role]

    def set_data(self, values: Sequence, role: str | None = None, labels: Sequence[str] | None = None) -> None:
        role = role or getattr(self, "_role", "accent")
        _resolve(self.tokens, role)
        self._role = role
        self._labels = [str(x) for x in labels] if labels is not None else []
        self._raw = [(v,) for v in (values or ())]
        self._values = [clean_value(v) for v in (values or ())]
        self._refresh()

    def _label(self, i: int) -> str:
        return self._labels[i] if i < len(self._labels) else f"Item {i + 1}"

    def _geometry(self) -> list[tuple[QRectF, QRectF]]:
        """(slot, column) rectangles."""
        n = len(self._values)
        if not n:
            return []
        valid = [v for v in self._values if v is not None]
        top = max(valid) if valid else 0.0
        slot_w = self.width() / n
        w = max(2.0, min(14.0, slot_w * 0.7))
        out = []
        for i, v in enumerate(self._values):
            slot = QRectF(i * slot_w, 0, slot_w, self.height())
            h = 0.0 if (v is None or top <= 0) else max(2.0, self.height() * v / top) if v > 0 else 0.0
            out.append((slot, QRectF(slot.center().x() - w / 2, self.height() - h, w, h)))
        return out

    def summary(self) -> str:
        if not self._values:
            return "No data."
        valid = [v for v in self._values if v is not None]
        if not valid:
            return f"{len(self._values)} columns, no values available." + self._suffix()
        return (f"{len(self._values)} columns, from {format_number(min(valid))} to {format_number(max(valid))}." + self._suffix())

    def _hits(self):
        return [(slot, f"{self._label(i)}: {self._fmt(i)}") for i, (slot, _c) in enumerate(self._geometry())]

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(120, 32)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = self._painter()
        if not self._values:
            self._paint_empty(p)
            p.end()
            return
        p.setPen(Qt.NoPen)
        p.setBrush(self._color(self._role))
        for _slot, col in self._geometry():
            if col.height() > 0:
                p.drawRoundedRect(col, 1.5, 1.5)
        p.setPen(self._text_color("border"))
        p.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        p.end()


# ---- HBarList -----------------------------------------------------------------------------------------------------------------------
class HBarList(ChartBase):
    """Rows of ``label | bar | value``, all bars on one common scale (the largest valid value fills its track)."""

    kind = "bar list"

    def __init__(self, tokens: Tokens, items: Sequence = (), role: str = "accent",
                 formatter: Callable[[float], str] | None = None, parent: QWidget | None = None):
        super().__init__(tokens, parent)
        self._formatter = formatter
        self._default_role = role
        self.set_items(items)

    def _roles(self) -> list[str]:
        return [r for _l, _v, r in self._items]

    def set_items(self, items: Sequence) -> None:
        norm = _normalise(items, self._default_role)
        for _l, _v, role in norm:
            _resolve(self.tokens, role)
        self._items = norm
        self._raw = [tuple(i) for i in (items or ())]
        self._values = [clean_value(v) for _l, v, _r in norm]
        self._refresh()

    def _scale_max(self) -> float:
        valid = [v for v in self._values if v is not None]
        return max(valid) if valid else 0.0

    def fraction(self, index: int) -> float:
        v, top = self._values[index], self._scale_max()
        return 0.0 if v is None or top <= 0 else v / top

    def summary(self) -> str:
        if not self._items:
            return "No data."
        rows = "; ".join(f"{l}: {self._fmt(i)}" for i, (l, _v, _r) in enumerate(self._items))
        return f"{len(self._items)} rows. {rows}." + self._suffix()

    def _layout(self) -> list[tuple[QRectF, QRectF, QRectF, QRectF]]:
        """Per row: (row, label, track, value) rectangles."""
        fm, gap = self._metrics(), 8.0
        row_h = float(self.tokens["chart_row_height"])  # type: ignore[arg-type]
        bar_h = float(self.tokens["chart_bar_height"])  # type: ignore[arg-type]
        w = float(self.width())
        label_w = min(w * 0.38, max([fm.horizontalAdvance(l) for l, _v, _r in self._items] or [0]) + 2)
        value_w = max([fm.horizontalAdvance(self._fmt(i)) for i in range(len(self._items))] or [0]) + 2
        track_x = label_w + gap
        track_w = max(10.0, w - label_w - value_w - 2 * gap)
        out = []
        for i in range(len(self._items)):
            y = i * row_h
            out.append((QRectF(0, y, w, row_h), QRectF(0, y, label_w, row_h),
                        QRectF(track_x, y + (row_h - bar_h) / 2, track_w, bar_h), QRectF(w - value_w, y, value_w, row_h)))
        return out

    def _hits(self):
        return [(row, f"{self._items[i][0]}: {self._fmt(i)}") for i, (row, _l, _t, _v) in enumerate(self._layout())]

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(280, int(len(self._items) * float(self.tokens["chart_row_height"])) or 40)  # type: ignore[arg-type]

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(160, self.sizeHint().height())

    def _refresh(self) -> None:
        self.setFixedHeight(self.sizeHint().height())
        super()._refresh()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = self._painter()
        if not self._items:
            self._paint_empty(p)
            p.end()
            return
        fm = self._metrics()
        for i, (row, label, track, value) in enumerate(self._layout()):
            p.setPen(self._text_color("text"))
            p.drawText(label, Qt.AlignVCenter | Qt.AlignLeft, fm.elidedText(self._items[i][0], Qt.ElideRight, int(label.width())))
            p.setPen(Qt.NoPen)
            p.setBrush(self._text_color("track"))
            p.drawRoundedRect(track, track.height() / 2, track.height() / 2)
            f = self.fraction(i)
            if f > 0:
                bar = _bar_rect(track, f)
                bar.setWidth(max(bar.width(), track.height()))
                p.setBrush(self._color(self._items[i][2]))
                p.drawRoundedRect(bar, track.height() / 2, track.height() / 2)
            p.setPen(self._text_color("text" if self._values[i] is not None else "text_muted"))
            p.drawText(value, Qt.AlignVCenter | Qt.AlignRight, self._fmt(i))
        p.end()


# ---- ColumnChart --------------------------------------------------------------------------------------------------------------------
class ColumnChart(ChartBase):
    """Labelled columns with the value above each column and one common scale starting at zero."""

    kind = "column chart"

    def __init__(self, tokens: Tokens, items: Sequence = (), role: str = "accent",
                 formatter: Callable[[float], str] | None = None, height: int = 200, parent: QWidget | None = None):
        super().__init__(tokens, parent)
        self._formatter = formatter
        self._default_role = role
        self.setFixedHeight(max(80, int(height)))
        self.set_items(items)

    def _roles(self) -> list[str]:
        return [r for _l, _v, r in self._items]

    def set_items(self, items: Sequence) -> None:
        norm = _normalise(items, self._default_role)
        for _l, _v, role in norm:
            _resolve(self.tokens, role)
        self._items = norm
        self._raw = [tuple(i) for i in (items or ())]
        self._values = [clean_value(v) for _l, v, _r in norm]
        self._refresh()

    def fraction(self, index: int) -> float:
        valid = [v for v in self._values if v is not None]
        top = max(valid) if valid else 0.0
        v = self._values[index]
        return 0.0 if v is None or top <= 0 else v / top

    def summary(self) -> str:
        if not self._items:
            return "No data."
        cols = "; ".join(f"{l}: {self._fmt(i)}" for i, (l, _v, _r) in enumerate(self._items))
        return f"{len(self._items)} columns. {cols}." + self._suffix()

    def _geometry(self) -> list[tuple[QRectF, QRectF]]:
        fm = self._metrics()
        n = len(self._items)
        if not n:
            return []
        top_pad, bottom_pad = fm.height() + 6, fm.height() + 8
        plot_h = max(10.0, self.height() - top_pad - bottom_pad)
        slot_w = self.width() / n
        w = max(6.0, min(48.0, slot_w * 0.6))
        out = []
        for i in range(n):
            slot = QRectF(i * slot_w, 0, slot_w, self.height())
            h = plot_h * self.fraction(i)
            if self._values[i] and h < 2:
                h = 2.0  # a real, tiny value stays visible
            out.append((slot, QRectF(slot.center().x() - w / 2, top_pad + plot_h - h, w, h)))
        return out

    def _hits(self):
        return [(slot, f"{self._items[i][0]}: {self._fmt(i)}") for i, (slot, _c) in enumerate(self._geometry())]

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(360, self.height())

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = self._painter()
        if not self._items:
            self._paint_empty(p)
            p.end()
            return
        fm = self._metrics()
        base_y = self.height() - fm.height() - 8
        p.setPen(self._text_color("border"))
        p.drawLine(0, int(base_y), self.width(), int(base_y))
        for i, (slot, col) in enumerate(self._geometry()):
            if col.height() > 0:
                p.setPen(Qt.NoPen)
                p.setBrush(self._color(self._items[i][2]))
                p.drawRoundedRect(col, 3, 3)
            p.setPen(self._text_color("text" if self._values[i] is not None else "text_muted"))
            p.drawText(QRectF(slot.left(), col.top() - fm.height() - 3, slot.width(), fm.height() + 2), Qt.AlignCenter, self._fmt(i))
            p.setPen(self._text_color("text_secondary"))
            p.drawText(QRectF(slot.left() + 2, base_y + 4, slot.width() - 4, fm.height() + 2), Qt.AlignCenter,
                       fm.elidedText(self._items[i][0], Qt.ElideRight, int(slot.width() - 4)))
        p.end()


# ---- SupplierShareBar ---------------------------------------------------------------------------------------------------------------
class SupplierShareBar(ChartBase):
    """One stacked bar of parts of a whole, plus a legend with label, value and percentage.

    Segment sizes are each valid value's part of the sum of the valid values given. Segments are separated by a gap and every
    colour is named in the legend, so the chart never relies on colour alone.
    """

    kind = "share bar"

    def __init__(self, tokens: Tokens, items: Sequence = (), formatter: Callable[[float], str] | None = None,
                 parent: QWidget | None = None):
        super().__init__(tokens, parent)
        self._formatter = formatter
        self.set_items(items)

    def _roles(self) -> list[str]:
        return [r for _l, _v, r in self._items]

    def set_items(self, items: Sequence) -> None:
        norm = []
        for i, (label, value, role) in enumerate(_normalise(items, "")):
            norm.append((label, value, role or SHARE_ROLES[i % len(SHARE_ROLES)]))
        for _l, _v, role in norm:
            _resolve(self.tokens, role)
        self._items = norm
        self._raw = [tuple(i) for i in (items or ())]
        self._values = [clean_value(v) for _l, v, _r in norm]
        self._refresh()

    def total(self) -> float:
        return float(sum(v for v in self._values if v is not None))

    def share(self, index: int) -> float:
        v, t = self._values[index], self.total()
        return 0.0 if v is None or t <= 0 else v / t

    def _pct(self, index: int) -> str:
        return EMPTY_VALUE if self._values[index] is None or self.total() <= 0 else f"{self.share(index) * 100:.1f}%"

    def summary(self) -> str:
        if not self._items:
            return "No data."
        parts = "; ".join(f"{l}: {self._fmt(i)} ({self._pct(i)})" for i, (l, _v, _r) in enumerate(self._items))
        return f"Share of {len(self._items)} parts. {parts}." + self._suffix()

    _BAR_H = 14.0

    def _legend_row_h(self) -> float:
        return float(self.tokens["chart_row_height"]) - 6  # type: ignore[arg-type]

    def _bar_rects(self) -> list[QRectF]:
        t, x, rects = self.total(), 0.0, []
        w = float(self.width())
        for i in range(len(self._items)):
            seg = w * self.share(i) if t > 0 else 0.0
            rects.append(QRectF(x, 0, seg, self._BAR_H))
            x += seg
        return rects

    def _legend_rects(self) -> list[QRectF]:
        top = self._BAR_H + 10
        return [QRectF(0, top + i * self._legend_row_h(), self.width(), self._legend_row_h()) for i in range(len(self._items))]

    def _hits(self):
        tips = [f"{self._items[i][0]}: {self._fmt(i)} ({self._pct(i)})" for i in range(len(self._items))]
        return [(r, tips[i]) for i, r in enumerate(self._bar_rects()) if r.width() > 0] + \
               [(r, tips[i]) for i, r in enumerate(self._legend_rects())]

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(280, int(self._BAR_H + 10 + len(self._items) * self._legend_row_h()) if self._items else 40)

    def _refresh(self) -> None:
        self.setFixedHeight(self.sizeHint().height())
        super()._refresh()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = self._painter()
        if not self._items:
            self._paint_empty(p)
            p.end()
            return
        fm = self._metrics()
        p.setPen(Qt.NoPen)
        p.setBrush(self._text_color("track"))
        p.drawRoundedRect(QRectF(0, 0, self.width(), self._BAR_H), 4, 4)
        surface = QColor(str(self.tokens["surface"]))
        for i, r in enumerate(self._bar_rects()):
            if r.width() > 0:
                p.setBrush(self._color(self._items[i][2]))
                p.drawRect(r)
                p.setBrush(surface)
                p.drawRect(QRectF(r.right() - 1, 0, 1.5, self._BAR_H))  # separator, so segments never merge
        for i, r in enumerate(self._legend_rects()):
            sw = QRectF(r.left(), r.center().y() - 5, 10, 10)
            p.setPen(Qt.NoPen)
            p.setBrush(self._color(self._items[i][2]))
            p.drawRoundedRect(sw, 2, 2)
            right = f"{self._fmt(i)}   {self._pct(i)}"
            rw = fm.horizontalAdvance(right) + 2
            p.setPen(self._text_color("text"))
            p.drawText(QRectF(r.right() - rw, r.top(), rw, r.height()), Qt.AlignVCenter | Qt.AlignRight, right)
            p.drawText(QRectF(r.left() + 18, r.top(), max(0.0, r.width() - rw - 24), r.height()), Qt.AlignVCenter | Qt.AlignLeft,
                       fm.elidedText(self._items[i][0], Qt.ElideRight, int(max(0.0, r.width() - rw - 24))))
        p.end()
