"""Breakpoints and a small re-flowing grid for the application shell and the Purchase Analytics frame (Stage 7B.1b).

Nothing here depends on data or on the API. ``ResponsiveGrid`` only moves its child widgets between rows and columns when the width it
is given changes; it never creates timers, never loads anything and never scrolls horizontally on its own.
"""
from __future__ import annotations

from typing import Callable, Iterable, Sequence

from PySide6.QtCore import QSize
from PySide6.QtWidgets import QGridLayout, QWidget

WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT = 780, 560
WINDOW_DEFAULT_WIDTH, WINDOW_DEFAULT_HEIGHT = 1180, 720
RAIL_BELOW_WIDTH = 900              # window width below which the sidebar becomes a 64 px icon rail
RAIL_WIDTH, SIDEBAR_WIDTH = 64, 208
CONTENT_MAX_WIDTH = 1480            # the page content is centred and never wider than this
PAGE_PADDING = 20
GRID_GAP = 12
KPI_MIN_WIDTH = 190                 # a KPI card is never narrower than this
KPI_MAX_COLUMNS = 5
PANELS_TWO_COLUMN_MIN = 960         # panels sit side by side from this content width


def rail_for_window_width(width: int) -> bool:
    """True when the sidebar should be the icon rail (below 900 px, expanded at 900 px and above)."""
    return width < RAIL_BELOW_WIDTH


def columns_for_width(width: int, min_item_width: int, gap: int, max_columns: int) -> int:
    """How many columns of at least ``min_item_width`` fit into ``width`` (at least 1, at most ``max_columns``)."""
    if width <= 0 or min_item_width <= 0:
        return 1
    return max(1, min(max_columns, (width + gap) // (min_item_width + gap)))


def kpi_columns(width: int) -> int:
    return columns_for_width(width, KPI_MIN_WIDTH, GRID_GAP, KPI_MAX_COLUMNS)


def panel_columns(width: int) -> int:
    return 2 if width >= PANELS_TWO_COLUMN_MIN else 1


class ResponsiveGrid(QWidget):
    """Lays child widgets out in as many equal columns as ``columns_for(width)`` allows.

    ``full_width`` lists the indexes of widgets that always get a row of their own spanning every column.
    """

    def __init__(self, columns_for: Callable[[int], int], min_item_width: int, gap: int = GRID_GAP,
                 full_width: Iterable[int] = (), parent: QWidget | None = None):
        super().__init__(parent)
        self._columns_for = columns_for
        self._min_item_width = int(min_item_width)
        self._full = frozenset(full_width)
        self._widgets: list[QWidget] = []
        self._cols = 0
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(gap)

    @property
    def column_count(self) -> int:
        return self._cols

    def set_widgets(self, widgets: Sequence[QWidget]) -> None:
        self._widgets = list(widgets)
        for w in self._widgets:
            w.setParent(self)
        self._cols = 0
        self._relayout(self.width())

    def positions(self) -> list[tuple[int, int, int, int]]:
        """(row, column, row span, column span) of every widget, in order."""
        out = []
        for w in self._widgets:
            r, c, rs, cs = self._grid.getItemPosition(self._grid.indexOf(w))
            out.append((r, c, rs, cs))
        return out

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._min_item_width, 0)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._relayout(event.size().width())

    def _relayout(self, width: int) -> None:
        n = max(1, min(max(1, len(self._widgets)), int(self._columns_for(width))))
        if n == self._cols:
            return
        previous = self._cols
        for w in self._widgets:
            self._grid.removeWidget(w)
        row = col = 0
        for i, w in enumerate(self._widgets):
            if i in self._full:
                if col:
                    row, col = row + 1, 0
                self._grid.addWidget(w, row, 0, 1, n)
                row, col = row + 1, 0
            else:
                self._grid.addWidget(w, row, col)
                col += 1
                if col == n:
                    row, col = row + 1, 0
            w.show()
        for c in range(max(previous, n)):
            self._grid.setColumnStretch(c, 1 if c < n else 0)
        self._cols = n
        self.updateGeometry()
