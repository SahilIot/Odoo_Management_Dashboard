
from __future__ import annotations
from typing import Mapping
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from desktop.ui.components import Dropdown, IconTile, SearchField
from desktop.ui.table_section import ANY, SERVICE_ORDER, TableSection, View
from desktop.ui.responsive import CONTENT_MAX_WIDTH, PAGE_PADDING
from desktop.ui.shell import ElidedLabel
from desktop.ui.widgets import StatusChip, Themed

Tokens = Mapping[str, object]

ENVIRONMENT_LABEL = "Environment label: TEST (configured, not independently verified)."
ALL_VENDORS = "All vendors"
CACHED_NOTE = "Cached from the last synchronisation, not a live Odoo query."

class FilterBar(QWidget, Themed):

    changed = Signal(object)                             # View
    def __init__(self, section: TableSection, tokens: Tokens, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("filter_bar")
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        # first in the bar, on every list: each page has its own bar, so each section keeps its own choice
        self.company = self._dropdown(("Company", tuple((k, f"Company: {label}") for k, label in section.COMPANIES)))
        if len(section.COMPANIES) == 1:                         # one company: the selector only names it
            self.company.setEnabled(False)
            self.company.setMinimumWidth(158)
        row.addWidget(self.company, 0)
        self.group = self._dropdown(section.GROUP_FILTER)
        if self.group is not None:
            row.addWidget(self.group, 0)
        self.search = SearchField(tokens, section.SEARCH_HINT)
        self.search.setMinimumWidth(120)
        self.search.setMaximumWidth(380)
        self.search.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.search.searched.connect(self._emit)
        row.addWidget(self.search, 3)
        self.status = self._dropdown(section.STATUS_FILTER)
        self.vendor = self._dropdown((section.VENDOR_FILTER, ((ANY, ALL_VENDORS),)) if section.VENDOR_FILTER else None)
        if self.vendor is not None:                             # vendor names can be long: the box stays narrow, its open list does not
            self.vendor.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            self.vendor.setMinimumContentsLength(14)
            self.vendor.view().setMinimumWidth(320)
            self.vendor.view().setTextElideMode(Qt.ElideRight)
            section.updated.connect(lambda: self.offer_vendors(section.vendor_options()))
        self.dates = self._dropdown(section.DATE_FILTER)
        self.order = self._dropdown(("Sort by", section.ORDERS) if section.ORDERS else None)
        self.clear_button = QPushButton("Clear")
        self.clear_button.setObjectName("clear_filters")
        self.clear_button.setAccessibleName("Clear search, filters and sorting")
        self.clear_button.setCursor(Qt.PointingHandCursor)
        self.clear_button.clicked.connect(self.reset)
        self.clear_button.hide()
        for box in (self.status, self.vendor, self.dates):
            if box is not None:
                row.addWidget(box, 0)
        row.addWidget(self.clear_button, 0)
        row.addStretch(1)
        if self.order is not None:
            row.addWidget(self.order, 0)
        self._last = View()
        self._preset: View | None = None                 # what another page asked for, until the reader changes it
        self._quiet = False
        self._restyle()

    def _dropdown(self, spec) -> Dropdown | None:
        if spec is None:
            return None
        box = Dropdown(self.tokens, spec[0], spec[1])
        box.currentIndexChanged.connect(self._emit)
        return box

    def view(self) -> View:
        return View(self.search.text().strip(), self.status.key if self.status else ANY, self.dates.key if self.dates else ANY,
                    self.order.key if self.order else SERVICE_ORDER, self.company.key, self.vendor.key if self.vendor else ANY,
                    self.group.key if self.group else ANY)

    def offer_vendors(self, options: tuple[tuple[str, str], ...] | None) -> None:
        if options is None:
            return
        chosen, name = self.vendor.key, self.vendor.currentText()
        wanted = [(ANY, ALL_VENDORS), *options]
        if chosen not in dict(wanted):
            wanted.append((chosen, name))
        if wanted == [(str(self.vendor.itemData(i)), self.vendor.itemText(i)) for i in range(self.vendor.count())]:
            return
        self.vendor.blockSignals(True)                          # another set of choices is not another choice
        self.vendor.clear()
        for key, label in wanted:
            self.vendor.addItem(label, key)
        self.vendor.setCurrentIndex(self.vendor.findData(chosen))
        self.vendor.blockSignals(False)

    def reset(self) -> None:
        self._set()
        self.search.setFocus()

    def preset(self, group: str) -> None:
        self._set(group)
        self._preset = self.view()

    def drop_preset(self) -> None:                       # the whole list again, unless the reader has chosen something since
        if self._preset is not None and self.view() == self._preset:
            self._set()
        self._preset = None

    def _set(self, group: str = ANY) -> None:
        self._quiet = True
        self.search.clear()
        for box in (self.company, self.status, self.vendor, self.dates, self.order):
            if box is not None:
                box.setCurrentIndex(0)
        if self.group is not None:
            self.group.setCurrentIndex(max(0, self.group.findData(group)))
        self._quiet = False
        self._emit()

    def _emit(self, *_args) -> None:
        view = self.view()
        self.clear_button.setVisible(view.active or view.company != ANY or view.group != ANY)
        self._mark_company(view.company != ANY)
        if not self._quiet and view != self._last:
            self._last = view
            self.changed.emit(view)

    def _mark_company(self, chosen: bool) -> None:           # a chosen company stands out from "All companies"
        t = self.tokens
        self.company.setStyleSheet(f"QComboBox {{ background: {t['accent_soft']}; color: {t['accent']}; border-color: {t['accent']}; "
                                   f"font-weight: {t['weight_semibold']}; }}" if chosen else "")

    def _restyle(self) -> None:
        t = self.tokens
        if hasattr(self, "company"):
            self._mark_company(self.company.key != ANY)
        self.setStyleSheet(f"QLineEdit, QComboBox {{ border-color: {t['border_control']}; }} QLineEdit:hover, QComboBox:hover {{ border-color: {t['border_strong']}; }} "
                           f"QLineEdit:focus, QComboBox:focus {{ border-color: {t['focus']}; }}")
        self.clear_button.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {t['accent']}; border: {t['border_width']}px solid transparent; padding: 0 {t['space_2']}px; }} "
            f"QPushButton:hover {{ background: {t['accent_soft']}; }} QPushButton:focus {{ border: {t['focus_width']}px solid {t['focus']}; }}")

class DetailPage(QScrollArea, Themed):
    session_expired = Signal()

    def __init__(self, tokens: Tokens, title: str, section: QWidget, parent: QWidget | None = None, *, icon: str = "dashboard",
                 accent: str = "info"):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("detail_page")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setAccessibleName(title)
        self.section = section
        canvas = QWidget()
        canvas.setObjectName("detail_canvas")
        outer = QHBoxLayout(canvas)
        outer.setContentsMargins(PAGE_PADDING, 4, PAGE_PADDING, 16)
        outer.setSpacing(0)
        self.content = QWidget()
        self.content.setObjectName("detail_content")
        self.content.setMaximumWidth(CONTENT_MAX_WIDTH)
        outer.addStretch(1)
        outer.addWidget(self.content, 100)
        outer.addStretch(1)
        col = QVBoxLayout(self.content)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(14)

        header = QHBoxLayout()
        header.setSpacing(14)
        self.icon_tile = IconTile(icon, accent, tokens, 44, 24)
        words = QVBoxLayout()
        words.setSpacing(2)
        line = QHBoxLayout()
        line.setSpacing(12)
        self.title_label = ElidedLabel(title)
        self.title_label.setObjectName("page_title")
        self.title_label.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        self.count_pill = QLabel("")
        self.count_pill.setObjectName("count_pill")
        self.count_pill.setTextFormat(Qt.PlainText)
        self.count_pill.setFixedHeight(22)
        self.count_pill.hide()
        line.addWidget(self.title_label, 0)
        line.addWidget(self.count_pill, 0, Qt.AlignVCenter)
        line.addStretch(1)
        self.note_label = QLabel(CACHED_NOTE)
        self.note_label.setObjectName("cached_note")
        self.note_label.setTextFormat(Qt.PlainText)
        self.note_label.setWordWrap(True)
        words.addLayout(line)
        words.addWidget(self.note_label)
        header.addWidget(self.icon_tile, 0, Qt.AlignVCenter)
        header.addLayout(words, 1)
        if isinstance(section, TableSection):
            header.addWidget(section.refresh_button, 0, Qt.AlignVCenter)       # the list's own button, shown beside the title
            section.heading_row.hide()                                       # the page title already names the list
            section.updated.connect(self._show_count)
        col.addLayout(header)

        self.environment_chip = StatusChip(ENVIRONMENT_LABEL, "info", tokens)
        self.environment_chip.setObjectName("environment_chip")
        self.filters: FilterBar | None = None
        if isinstance(section, TableSection):
            self.filters = FilterBar(section, tokens)
            self.filters.changed.connect(section.apply_view)
            self.filters.setEnabled(section.connected)
            col.addWidget(self.filters)
        if hasattr(section, "session_expired"):
            section.session_expired.connect(self.session_expired)
        col.addWidget(section, 1)
        col.addWidget(self.environment_chip, 0, Qt.AlignLeft)
        self.setWidget(canvas)
        self._restyle()

    @property
    def loaded(self) -> bool:
        return bool(getattr(self.section, "loaded", False))

    def ensure_loaded(self) -> None:
        if hasattr(self.section, "ensure_loaded"):
            self.section.ensure_loaded()

    def reload(self) -> None:
        if hasattr(self.section, "reload"):
            self.section.reload()

    def invalidate(self) -> None:
        if hasattr(self.section, "invalidate"):
            self.section.invalidate()

    def _show_count(self) -> None:
        self.count_pill.setVisible(self.section.count_label.text() != "")       # nothing is claimed after a failed request
        self.count_pill.setText(f"{self.section.total:,} record" + ("" if self.section.total == 1 else "s"))

    def _restyle(self) -> None:
        t = self.tokens
        self.setStyleSheet(f"QScrollArea#detail_page {{ background: {t['bg']}; border: none; }} "
                           f"QWidget#detail_canvas, QWidget#detail_content {{ background: {t['bg']}; }}")
        self.icon_tile.set_tokens(t)
        self.note_label.setStyleSheet(f"color: {t['text_muted']}; font-size: {t['font_body']}pt; background: transparent;")
        self.count_pill.setStyleSheet(f"color: {t['accent']}; background: {t['accent_soft']}; border-radius: 11px; padding: 0 11px; "
                                      f"font-size: {t['font_caption']}pt; font-weight: {t['weight_semibold']};")
