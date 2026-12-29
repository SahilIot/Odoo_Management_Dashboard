# The dashboard's four key figures. Each one leads to the existing list, or lists, behind it.
from __future__ import annotations
from typing import Mapping
from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QMenu, QWidget
from desktop.api.overview_models import CRITICAL, OVERDUE, Overview, OverviewList
from desktop.ui.components import IconTile
from desktop.ui.incoming_qc_section import UNVERIFIED_GROUP
from desktop.ui.table_section import ANY
from desktop.ui.widgets import KpiCard, Themed, _IconLabel

Tokens = Mapping[str, object]
TOTAL, UNVERIFIED = "total", "unverified"
# key -> (title, icon, colour, what is counted, action). Critical and Overdue use the colours that their cards have always had.
FIGURES = {TOTAL: ("Total pending", "receipt", "accent", "Every record counted once", "View lists"),
           CRITICAL: ("Critical", "alert_shield", "overdue", "Delayed Orders and Stage Aging", "View lists"),
           OVERDUE: ("Overdue", "follow_up", "warning", "Past the limit of the other lists", "View lists"),
           UNVERIFIED: ("Unverified", "info", "info", "Not in total · Ready time unknown", "View receipts")}
COLUMNS_FROM = ((860, 4), (0, 2))
NOT_READY = "Not available. Use Refresh to try again."
LOADING = "Loading…"
INCOMPLETE_ONE = "So far · this list is not complete"
NO_FIGURE = "—"

class KpiTile(KpiCard):
    """One figure. The line at the bottom says where a click leads; it is shown only while there is something to open."""
    def __init__(self, tokens: Tokens, key: str, opens_menu: bool):
        self._look = FIGURES[key]
        self.key, self.ready = key, False
        self.tile = self.action_label = None
        super().__init__(self._look[0], None, tokens, self._look[3], interactive=True)
        self.setMinimumHeight(132)
        self.tile = IconTile(self._look[1], self._look[2], tokens, 32, 18)
        self.layout().itemAt(0).layout().insertWidget(0, self.tile)
        foot = QHBoxLayout()
        foot.setSpacing(4)
        self.action_label = QLabel(self._look[4])
        self.action_label.setTextFormat(Qt.PlainText)
        self.hint = _IconLabel("chevron_down" if opens_menu else "chevron_right", "accent", 14, tokens)
        foot.addWidget(self.action_label)
        foot.addWidget(self.hint)
        foot.addStretch(1)
        self.layout().addLayout(foot)
        self.setAccessibleDescription("Choose one of the lists behind this figure" if opens_menu else "Open these receipts")
        self.show_figure(None, LOADING, ready=False)

    def show_figure(self, value: int | None, caption: str | None = None, *, ready: bool = True) -> None:
        self.ready = ready
        for part in (self.action_label, self.hint):
            part.setVisible(ready)
        self.setCursor(Qt.PointingHandCursor if ready else Qt.ArrowCursor)
        self.setToolTip(self.accessibleDescription() if ready else "")
        self._value = value
        self.set_value(NO_FIGURE if value is None else f"{value:,}", caption or self._look[3])

    def _restyle(self) -> None:
        super()._restyle()
        t = self.tokens
        if self.action_label is None:
            return
        self.tile.set_tokens(t)
        self.title_label.setStyleSheet(f"color: {t['text']}; font-size: {t['font_body']}pt; font-weight: {t['weight_semibold']}; background: transparent; border: none;")
        self.action_label.setStyleSheet(f"color: {t['accent']}; font-size: {t['font_caption']}pt; font-weight: {t['weight_semibold']}; background: transparent; border: none;")
        if self._value and self.key in (CRITICAL, OVERDUE):          # a figure that needs attention has the colour of its cards; zero stays quiet
            self.value_label.setStyleSheet(f"color: {t[self._look[2]]}; font-size: {t['font_count']}pt; font-weight: {t['weight_bold']}; background: transparent; border: none;")
        else:
            self.value_label.setStyleSheet(f"color: {t['text' if self._value is not None else 'text_muted']}; font-size: {t['font_count']}pt; "
                                           f"font-weight: {t['weight_bold']}; background: transparent; border: none;")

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
        self.tiles[UNVERIFIED].show_figure(None if ready.problem and not data.unverified else data.unverified, INCOMPLETE_ONE if ready.problem else None)

    def show_loading(self) -> None:                      # only while there is no figure yet; known figures stay on screen during a refresh
        if self.overview is None:
            for tile in self.tiles.values():
                tile.show_figure(None, LOADING, ready=False)

    def show_failure(self) -> None:
        self.overview = None
        for tile in self.tiles.values():
            tile.show_figure(None, NOT_READY, ready=False)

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
