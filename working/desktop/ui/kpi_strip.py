# The dashboard's four key figures. Each one leads to the existing list, or lists, behind it.
from __future__ import annotations
from typing import Mapping
from PySide6.QtCore import QPoint, Signal
from PySide6.QtWidgets import QGridLayout, QMenu, QWidget
from desktop.api.overview_models import CRITICAL, OVERDUE, Overview, OverviewList
from desktop.ui.incoming_qc_section import UNVERIFIED_GROUP
from desktop.ui.table_section import ANY
from desktop.ui.widgets import KpiCard, Themed, _IconLabel

Tokens = Mapping[str, object]
TOTAL, UNVERIFIED = "total", "unverified"
# key -> (title, icon, colour, what is counted). Critical and Overdue use the colours that their cards have always had.
FIGURES = {TOTAL: ("Total pending", "receipt", "accent", "Every record counted once"),
           CRITICAL: ("Critical", "alert_shield", "overdue", "Delayed Orders and Stage Aging"),
           OVERDUE: ("Overdue", "follow_up", "warning", "Past the limit of the other lists"),
           UNVERIFIED: ("Unverified", "info", "info", "Ready time not confirmed · not in the total")}
COLUMNS_FROM = ((860, 4), (0, 2))
NOT_READY = "Not available"

class KpiTile(KpiCard):
    def __init__(self, tokens: Tokens, key: str, opens_menu: bool):
        self._look = FIGURES[key]
        super().__init__(self._look[0], None, tokens, self._look[3], icon=self._look[1], interactive=True)
        self.key = key
        self._icon.set_icon(self._look[1], self._look[2])
        self.hint = _IconLabel("chevron_down" if opens_menu else "chevron_right", "text_muted", 14, tokens)
        self.layout().itemAt(0).layout().addWidget(self.hint)
        self.setToolTip("Choose one of the lists behind this figure" if opens_menu else "Open these receipts")
        self.setAccessibleDescription(self.toolTip())

    def show_figure(self, value: int | None, caption: str | None = None) -> None:
        self.set_value(None if value is None else f"{value:,}", caption or self._look[3])

class KpiStrip(QWidget, Themed):
    chosen = Signal(str, str)                            # list key, history group (ANY: the usual view)

    def __init__(self, tokens: Tokens, titles: Mapping[str, str], parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("kpi_strip")
        self.setAccessibleName("Key figures")
        self._titles = titles
        self.overview: Overview | None = None
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(14)
        self.tiles = {key: KpiTile(tokens, key, opens_menu=key != UNVERIFIED) for key in FIGURES}
        for key, tile in self.tiles.items():
            tile.clicked.connect(lambda k=key: self._clicked(k))
        self._columns = 0
        self.fit(COLUMNS_FROM[0][0])

    def fit(self, width: int) -> None:
        columns = next(c for start, c in COLUMNS_FROM if width >= start)
        if columns == self._columns:
            return
        self._columns = columns
        for i, tile in enumerate(self.tiles.values()):
            self.grid.addWidget(tile, i // columns, i % columns)
        for c in range(4):
            self.grid.setColumnStretch(c, 1 if c < columns else 0)

    #  figures 
    def show_overview(self, data: Overview) -> None:
        self.overview = data
        for key, value in ((TOTAL, data.total), (CRITICAL, data.critical), (OVERDUE, data.overdue)):
            missing = data.incomplete(None if key == TOTAL else key)
            caption = None if not missing else f"So far · {len(missing)} list{'' if len(missing) == 1 else 's'} not complete"
            self.tiles[key].show_figure(None if missing and not value else value, caption)       # nothing read yet is not "0"
        ready = data.list_of("ready")
        self.tiles[UNVERIFIED].show_figure(None if ready.problem and not data.unverified else data.unverified)

    def show_failure(self) -> None:
        self.overview = None
        for tile in self.tiles.values():
            tile.show_figure(None, NOT_READY)

    #  where a figure leads 
    def _clicked(self, key: str) -> None:
        if self.overview is None:
            return
        if key == UNVERIFIED:
            self.chosen.emit("ready", UNVERIFIED_GROUP)
            return
        tile, menu = self.tiles[key], self.menu(key)
        menu.setMinimumWidth(tile.width())
        menu.popup(tile.mapToGlobal(QPoint(0, tile.height() + 4)))

    def menu(self, key: str) -> QMenu:
        lists = [x for x in self.overview.lists if key in (TOTAL, x.severity)]
        menu = QMenu(self)
        menu.aboutToHide.connect(menu.deleteLater)
        for found in lists:
            action = menu.addAction(f"{self._titles[found.key]}\t{self._count(found)}")
            action.triggered.connect(lambda _=False, k=found.key: self.chosen.emit(k, ANY))
        twice = sum(x.total - x.counted for x in lists)
        if twice:
            menu.addSeparator()
            note = menu.addAction(f"{twice:,} of these {'is' if twice == 1 else 'are'} also in another list and counted there")
            note.setEnabled(False)
        return menu

    @staticmethod
    def _count(found: OverviewList) -> str:
        return f"{found.total:,}" if found.problem is None else f"{found.total:,} so far" if found.total else "not complete yet"

    def _restyle(self) -> None:                          # the tiles style themselves
        pass
