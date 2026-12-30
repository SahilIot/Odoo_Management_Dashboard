from __future__ import annotations
import re
from dataclasses import dataclass
from typing import Mapping, Sequence
from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QFontMetricsF, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QHeaderView, QStyle, QStyledItemDelegate, QTableWidget, QTableWidgetItem, QWidget)
from desktop.ui.clean import style_table
from desktop.ui.fonts import figures
from desktop.ui.formatting import split_stamp
from desktop.ui.icons import draw_icon
from desktop.ui.widgets import Themed

Tokens = Mapping[str, object]
KIND_ROLE, STATE_ROLE, SUFFIX_ROLE, PROGRESS_ROLE = Qt.UserRole + 10, Qt.UserRole + 11, Qt.UserRole + 12, Qt.UserRole + 13
TEXT, REFERENCE, MUTED, BADGE, FIGURE, STAMP, LINK = "text", "reference", "muted", "badge", "figure", "stamp", "link"
PAD = 12
TIGHT = 0.96                                         # a little too narrow is not yet a reason to leave a column out
ELASTIC_WEIGHT, ELASTIC_SHRINK = 1.0, 0.65           # columns of running text give way first when the window is narrow

@dataclass(frozen=True)
class Column:

    title: str
    weight: float = 1.0
    minimum: int = 80
    fixed: bool = False
    leaves: int = 0                          # in a window that is too narrow for all columns, the one with 1 is left out first, then 2; 0 always stays

@dataclass(frozen=True)
class Cell:

    text: str
    kind: str = TEXT
    state: str = "neutral"
    suffix: str = ""
    progress: float | None = None
    tip: str | None = None

    def item(self) -> QTableWidgetItem:
        item = QTableWidgetItem(self.text)
        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
        item.setToolTip(self.text if self.tip is None else self.tip)
        for role, value in ((KIND_ROLE, self.kind), (STATE_ROLE, self.state), (SUFFIX_ROLE, self.suffix), (PROGRESS_ROLE, self.progress)):
            item.setData(role, value)
        return item

def _needs(columns: Sequence[Column]) -> float:        # the width at which every column is still readable
    return sum(c.minimum * (ELASTIC_SHRINK if c.weight >= ELASTIC_WEIGHT and not c.fixed else 1) for c in columns)

def column_widths(columns: Sequence[Column], available: int) -> list[int]:
    kept = list(range(len(columns)))
    for i in sorted((i for i in kept if columns[i].leaves), key=lambda i: columns[i].leaves):
        if _needs([columns[k] for k in kept]) * TIGHT <= available:
            break
        kept.remove(i)
    widths = dict(zip(kept, _widths([columns[k] for k in kept], available)))
    return [widths.get(i, 0) for i in range(len(columns))]

def _widths(columns: Sequence[Column], available: int) -> list[int]:
    room = max(0, available - sum(c.minimum for c in columns if c.fixed))
    loose = [i for i, c in enumerate(columns) if not c.fixed]
    out = [float(c.minimum) for c in columns]
    spare = room - sum(out[i] for i in loose)
    if spare >= 0:
        weights = sum(columns[i].weight for i in loose) or 1.0
        for i in loose:
            out[i] += spare * columns[i].weight / weights
    else:
        elastic = [i for i in loose if columns[i].weight >= ELASTIC_WEIGHT]
        give = min(-spare, sum(out[i] for i in elastic) * (1 - ELASTIC_SHRINK))
        total = sum(out[i] for i in elastic) or 1.0
        for i in elastic:
            out[i] -= give * out[i] / total
        scale = room / max(1.0, sum(out[i] for i in loose))
        for i in loose:
            out[i] *= scale
    widths = [int(w) for w in out]
    if loose:
        widths[loose[0]] += max(0, available - sum(widths))
    return widths

class RecordDelegate(QStyledItemDelegate):
    def __init__(self, table: "RecordTable"):
        super().__init__(table)
        self._table = table
    def sizeHint(self, _option, _index) -> QSize:  # noqa: N802
        return QSize(60, int(self._table.tokens["row_height"]))
    # helpers 
    def _font(self, base: QFont, size: str = "font_body", weight: str = "weight_regular") -> QFont:
        t = self._table.tokens
        font = figures(base)
        font.setUnderline(False)
        font.setPointSizeF(float(t[size]))
        font.setWeight(QFont.Weight(int(t[weight])))
        return font

    @staticmethod
    def _lines(text: str, metrics: QFontMetricsF, width: float) -> list[str]:
        if metrics.horizontalAdvance(text) <= width:
            return [text]
        cut = 0
        for m in re.finditer(r"[ /]", text):
            if metrics.horizontalAdvance(text[:m.end()].rstrip()) > width:
                break
            cut = m.end()
        if cut == 0:
            return [metrics.elidedText(text, Qt.ElideRight, width)]
        return [text[:cut].rstrip(), metrics.elidedText(text[cut:], Qt.ElideRight, width)]

    def _draw_lines(self, p: QPainter, box: QRectF, lines: Sequence[tuple[str, QFont, QColor]]) -> None:
        heights = [QFontMetricsF(font).height() + 1 for _, font, _ in lines]
        y = box.center().y() - sum(heights) / 2
        for (text, font, colour), height in zip(lines, heights):
            p.setFont(font)
            p.setPen(colour)
            metrics = QFontMetricsF(font)
            p.drawText(QPointF(box.left(), y + (height + metrics.ascent() - metrics.descent()) / 2), metrics.elidedText(text, Qt.ElideRight, box.width()))
            y += height

    # painting 
    def paint(self, p: QPainter, option, index) -> None:
        t, row = self._table.tokens, index.row()
        ink = lambda key: QColor(str(t[key]))
        selected, hovered = bool(option.state & QStyle.State_Selected), row == self._table.hovered_row
        area = QRectF(option.rect)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(option.rect, ink("selection_bg" if selected else "row_hover" if hovered else "surface_alt" if row % 2 else "surface"))
        p.setPen(QPen(ink("divider"), 1))
        p.drawLine(QPointF(area.left(), area.bottom() - 0.5), QPointF(area.right(), area.bottom() - 0.5))
        if index.column() == 0 and selected and self._table.hasFocus():
            p.setPen(Qt.NoPen)
            p.setBrush(ink("focus"))
            p.drawRoundedRect(QRectF(area.left() + 2, area.top() + 8, 3, area.height() - 16), 1.5, 1.5)
        text, kind = str(index.data(Qt.DisplayRole) or ""), index.data(KIND_ROLE) or TEXT
        state, suffix = str(index.data(STATE_ROLE) or "neutral"), str(index.data(SUFFIX_ROLE) or "")
        box = area.adjusted(PAD, 4, -PAD / 2, -4)
        body = self._font(option.font)
        if kind == LINK:
            self._link(p, box, text, ink, hovered)
        elif kind == BADGE:
            self._badge(p, box, text, t, state)
        elif kind == FIGURE:
            self._figure(p, box, text + suffix, index.data(PROGRESS_ROLE), ink, state)
        elif kind == STAMP:
            day, time = split_stamp(text)
            if QFontMetricsF(body).horizontalAdvance("30 Nov 2026") > box.width():
                day = re.sub(r" \d\d(\d\d)$", r" \1", day)                        # '17 Dec 26' in the whole column, not a cut-off year
            lines = [(day, body, ink("text" if day != "—" else "text_muted"))]
            if time:
                lines.append((time, self._font(option.font, "font_caption"), ink("text_secondary" if selected else "text_muted")))
            self._draw_lines(p, box, lines)
        elif kind == REFERENCE:
            strong = self._font(option.font, weight="weight_semibold")
            self._draw_lines(p, box, [(line, strong, ink("text")) for line in self._lines(text, QFontMetricsF(strong), box.width())])
        else:
            colour = ink("text_secondary" if kind == MUTED else "text")
            if text == "—" and not selected:
                colour = ink("text_muted")
            self._draw_lines(p, box, [(line, body, colour) for line in self._lines(text, QFontMetricsF(body), box.width())])
        p.restore()

    def _badge(self, p: QPainter, box: QRectF, text: str, t: Tokens, state: str) -> None:
        font = self._font(p.font(), "font_caption", "weight_semibold")
        metrics = QFontMetricsF(font)
        label = metrics.elidedText(text, Qt.ElideRight, max(8.0, box.width() - 23))
        pill = QRectF(box.left() - 2, box.center().y() - 11, metrics.horizontalAdvance(label) + 25, 22)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(str(t[f"{state}_soft"])))
        p.drawRoundedRect(pill, 11, 11)
        p.setBrush(QColor(str(t[state])))
        p.drawEllipse(QPointF(pill.left() + 9.5, pill.center().y()), 3, 3)
        p.setFont(font)
        p.setPen(QColor(str(t[state])))
        p.drawText(pill.adjusted(16, 0, 0, 0), int(Qt.AlignVCenter | Qt.AlignLeft), label)

    def _figure(self, p: QPainter, box: QRectF, text: str, progress, ink, state: str) -> None:
        font = self._font(p.font(), weight="weight_semibold")
        colour = ink(state if state != "neutral" else "text")
        if progress is None:
            first, _, label = text.partition("\n")
            lines = [(first, font, colour)]
            if label:                                                    # a short qualifier under the figure
                lines.append((label, self._font(p.font(), "font_caption", "weight_semibold"), ink("warning")))
            self._draw_lines(p, box, lines)
            return
        self._draw_lines(p, box.adjusted(0, -4, 0, -8), [(text, font, colour)])
        track = QRectF(box.left(), box.center().y() + 9, min(84.0, box.width() - 6), 4)
        p.setPen(Qt.NoPen)
        p.setBrush(ink("track"))
        p.drawRoundedRect(track, 2, 2)
        if progress > 0:
            p.setBrush(ink(state if state != "neutral" else "text_muted"))
            p.drawRoundedRect(QRectF(track.left(), track.top(), max(4.0, track.width() * min(1.0, float(progress))), 4), 2, 2)

    def _link(self, p: QPainter, box: QRectF, text: str, ink, hovered: bool) -> None:
        font = self._font(p.font(), weight="weight_medium")
        font.setUnderline(True)
        metrics = QFontMetricsF(font)
        width = metrics.horizontalAdvance(text)
        self._draw_lines(p, QRectF(box.left(), box.top(), width + 2, box.height()), [(text, font, ink("accent"))])
        if box.width() >= width + 20:
            draw_icon(p, "external", QRectF(box.left() + width + 6 + (1 if hovered else 0), box.center().y() - 7, 13, 13), ink("accent").name(), 1.9)

class RecordTable(QTableWidget, Themed):
    open_requested = Signal(int)
    def __init__(self, tokens: Tokens, columns: Sequence[Column], name: str, accessible_name: str, parent: QWidget | None = None):
        super().__init__(0, len(columns), parent)
        self._init_theme(tokens)
        self.columns = tuple(columns)
        self.hovered_row = -1
        self.setObjectName(name)
        self.setAccessibleName(accessible_name)
        self.setHorizontalHeaderLabels([c.title for c in columns])
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setTabKeyNavigation(False)                          # Tab leaves the table; the arrow keys move between rows
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)   # every column always fits, so nothing is pushed out of sight
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setTextElideMode(Qt.ElideRight)
        self.setWordWrap(False)
        self.setMouseTracking(True)
        self.setMinimumHeight(260)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        header = self.horizontalHeader()
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(24)
        header.setSectionResizeMode(QHeaderView.Fixed)
        header.setHighlightSections(False)
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap)
        for i, c in enumerate(columns):
            self.horizontalHeaderItem(i).setToolTip(c.title)
        self.setItemDelegate(RecordDelegate(self))
        self.cellEntered.connect(self._entered)
        for key in (Qt.Key_Return, Qt.Key_Enter):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setContext(Qt.WidgetShortcut)
            shortcut.activated.connect(self._activate_current)
        self._restyle()

    def set_rows(self, rows: Sequence[Sequence[Cell | QTableWidgetItem]], to_top: bool = True) -> None:
        self.hovered_row = -1
        self.clearSelection()
        self.setRowCount(len(rows))
        for r, cells in enumerate(rows):
            for c, cell in enumerate(cells):
                self.setItem(r, c, cell.item() if isinstance(cell, Cell) else cell)
        if to_top:
            self.scrollToTop()

    def place(self) -> tuple[int, int, int]:
        first = self.rowAt(0)
        chosen = self.selectionModel().selectedRows()
        return chosen[0].row() if chosen else -1, first, -self.rowViewportPosition(first) if first >= 0 else 0

    def restore_place(self, selected: int, first: int, hidden: int) -> None:
        if selected >= 0:
            self.setCurrentCell(selected, 0)
        if first >= 0:
            self.doItemsLayout()                                  # the new rows need their positions before the list can be scrolled
            self.verticalScrollBar().setValue(self.verticalHeader().sectionPosition(first) + hidden)

    def _activate_current(self) -> None:
        if self.currentRow() >= 0:
            self.open_requested.emit(self.currentRow())

    #  layout and hover 
    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        widths = column_widths(self.columns, self.viewport().width())
        if widths == [self.columnWidth(i) for i in range(len(widths))]:
            return
        for i, width in enumerate(widths):
            self.setColumnHidden(i, width == 0)
            if width:
                self.setColumnWidth(i, width)
        self._fit_header(widths)

    def _fit_header(self, widths: Sequence[int]) -> None:
        font = QFont(self.font())
        font.setPointSizeF(float(self.tokens["font_caption"]))
        font.setWeight(QFont.Weight(int(self.tokens["weight_semibold"])))
        metrics = QFontMetrics(font)
        need = max(metrics.boundingRect(QRect(0, 0, max(10, w - 18), 1000), int(Qt.TextWordWrap), c.title).height()
                   for c, w in zip(self.columns, widths))
        self.horizontalHeader().setFixedHeight(max(int(self.tokens["table_header_height"]), need + 12))

    def _entered(self, row: int, column: int) -> None:
        self._hover(row)
        item = self.item(row, column)
        link = item is not None and item.data(KIND_ROLE) == LINK
        self.viewport().setCursor(Qt.PointingHandCursor if link else Qt.ArrowCursor)

    def _hover(self, row: int) -> None:
        if row != self.hovered_row:
            self.hovered_row = row
            self.viewport().update()

    def viewportEvent(self, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Leave:
            self._hover(-1)
        return super().viewportEvent(event)

    def _restyle(self) -> None:
        height = self.horizontalHeader().height()
        style_table(self, self.tokens)
        if self.isVisible():
            self.horizontalHeader().setFixedHeight(height)          # keeps the height that fits the current widths
        self.viewport().update()