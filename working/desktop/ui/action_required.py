# The most urgent records of all lists, as the service orders them: critical first, then the longest waiting.
from __future__ import annotations
from typing import Mapping
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget
from desktop.api.overview_models import CREATED, CRITICAL, READY_SINCE, SCHEDULED, STAGE_ENTRY, Overview, OverviewRecord
from desktop.api.purchase_models import ALERT_MODEL
from desktop.navigation import OPERATIONS
from desktop.ui.components import SkeletonTable
from desktop.ui.record_table import BADGE, FIGURE, INSIDE, LINK, REFERENCE, Cell, Column, RecordTable
from desktop.ui.stage_aging_section import STAGE_COLOURS
from desktop.ui.table_section import DASH, MessagePanel, duration_text
from desktop.ui.widgets import Themed

Tokens = Mapping[str, object]
TITLE = "Action required"
NOTE = "The most urgent records of all lists: critical first, then the longest waiting. Each record is shown once."
DETAILS_TEXT = "View Details"
NOTHING_TEXT = "No record needs action."
NOT_COMPLETE_TEXT = "No urgent record found so far. Not completely read yet: {names}."
MODULES = {o.key: o.title for o in OPERATIONS}           # the names of the lists in the sidebar
SEVERITIES = {CRITICAL: ("Critical", "overdue")}         # the theme's role "overdue" is red, "warning" is amber
OVERDUE_LOOK = ("Overdue", "warning")
AGE_NOTES = {CREATED: "Since creation", STAGE_ENTRY: "In this stage", READY_SINCE: "In Ready", SCHEDULED: "Past schedule"}
ORDER_AGE = "Order age"
UNKNOWN_AGE = "Not known"
# In the smallest window only the module gives way, so a reference, an age or a count is never cut off.
COLUMNS = (Column("Order", 0.9, 88), Column("Module", 1.0, 110), Column("Company", 0.2, 74, fixed=True), Column("Current status", 0.5, 80), Column("Pending age", 0.4, 90),
           Column("Delay Count", 0.1, 54), Column("Priority", 0.2, 90, fixed=True), Column("Details", 0, 104, fixed=True))
DETAILS_COLUMN = len(COLUMNS) - 1

def modules_text(record: OverviewRecord) -> str:
    return " / ".join(MODULES[k] for k in record.lists)

def age_note(record: OverviewRecord) -> str:             # what the age is counted from
    if record.delay_count is not None:
        return ORDER_AGE
    return AGE_NOTES[record.age_from] + ("" if record.verified else " · unverified")

def age_text(record: OverviewRecord) -> str:
    return UNKNOWN_AGE if record.age_seconds is None else duration_text(record.age_seconds)

def severity_look(record: OverviewRecord) -> tuple[str, str]:
    return SEVERITIES.get(record.severity, OVERDUE_LOOK)

def cells(record: OverviewRecord) -> tuple[Cell, ...]:
    number, (word, role) = record.number or "No number", severity_look(record)
    status = STAGE_COLOURS.get(record.status.casefold(), "neutral") if record.model == ALERT_MODEL else "info"
    return (Cell(number, REFERENCE), Cell(modules_text(record)), Cell(record.company or DASH), Cell(record.status, BADGE, status),
            Cell(age_text(record), FIGURE, note=age_note(record), tip=f"{age_note(record)}: {age_text(record)}"),
            Cell(DASH) if record.delay_count is None else Cell(f"{record.delay_count:,}", FIGURE), Cell(word, BADGE, role),
            Cell(DETAILS_TEXT, LINK, INSIDE, tip=f"Show {number} in {MODULES[record.lists[0]]}"))

class ActionTable(RecordTable):
    def __init__(self, tokens: Tokens):
        super().__init__(tokens, COLUMNS, "action_table", "Records that need action")
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

    def set_rows(self, rows, to_top: bool = True) -> None:
        super().set_rows(rows, to_top)
        self._fit_height()

    def _fit_header(self, widths) -> None:
        super()._fit_header(widths)
        self._fit_height()

    def _fit_height(self) -> None:
        self.setFixedHeight(self.horizontalHeader().height() + sum(self.rowHeight(r) for r in range(self.rowCount())))

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()                                   # goes on to the page

class ActionRequired(QFrame, Themed):
    details_requested = Signal(str, str)                 # list key, reference to find there ("" when the record has no number)

    def __init__(self, tokens: Tokens, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("action_required")
        self.setAccessibleName(TITLE)
        self.records: tuple[OverviewRecord, ...] = ()
        col = QVBoxLayout(self)
        col.setContentsMargins(1, 14, 1, 6)
        col.setSpacing(0)
        words = QVBoxLayout()
        words.setContentsMargins(18, 0, 18, 12)
        words.setSpacing(2)
        self.title_label, self.note_label = QLabel(TITLE), QLabel(NOTE)
        for label in (self.title_label, self.note_label):
            label.setTextFormat(Qt.PlainText)
            words.addWidget(label)
        self.note_label.setWordWrap(True)
        self.message = MessagePanel(tokens, "action_message")
        self.skeleton = SkeletonTable(tokens)
        self.table = ActionTable(tokens)
        self.table.hide()
        self.table.cellClicked.connect(lambda row, column: self.open_row(row) if column == DETAILS_COLUMN else None)
        self.table.open_requested.connect(self.open_row)
        col.addLayout(words)
        for part in (self.message, self.skeleton, self.table):
            col.addWidget(part)
        self._restyle()

    def show_loading(self) -> None:                      # only while there is nothing to show yet
        if not self.records:
            self.message.clear()
            self.skeleton.start()

    def show_overview(self, data: Overview) -> None:
        names = ", ".join(MODULES[x.key] for x in data.incomplete())
        place = self.table.place() if self.records else (-1, -1, 0)
        chosen = self.records[place[0]] if 0 <= place[0] < len(self.records) else None
        self._show(data.action)
        if chosen is not None:                           # the same record stays selected after a refresh
            row = next((i for i, r in enumerate(self.records) if (r.model, r.id) == (chosen.model, chosen.id)), -1)
            if row >= 0:
                self.table.setCurrentCell(row, 0)
        self.note_label.setText(f"{NOTE} Not completely read yet: {names}." if names and self.records else NOTE)
        if not self.records:
            self.message.show_message(*(("unsynced", NOT_COMPLETE_TEXT.format(names=names)) if names else ("empty", NOTHING_TEXT)))

    def show_failure(self, reason: str) -> None:
        self._show(())
        self.note_label.setText(NOTE)
        self.message.show_message("error", f"Error: {reason} Use Refresh to try again.")

    def _show(self, records: tuple[OverviewRecord, ...]) -> None:
        self.records = tuple(records)
        self.skeleton.stop()
        self.message.clear()
        self.table.set_rows([cells(r) for r in self.records])
        self.table.setVisible(bool(self.records))

    def open_row(self, row: int) -> None:
        if 0 <= row < len(self.records):
            record = self.records[row]
            self.details_requested.emit(record.lists[0], record.number or "")

    def _restyle(self) -> None:
        t = self.tokens
        self.setStyleSheet(f"QFrame#action_required {{ background: {t['surface']}; border: {t['border_width']}px solid {t['border']}; border-radius: {t['radius_lg']}px; }}")
        self.title_label.setStyleSheet(f"color: {t['text']}; font-size: {t['font_subtitle']}pt; font-weight: {t['weight_semibold']}; background: transparent;")
        self.note_label.setStyleSheet(f"color: {t['text_muted']}; font-size: {t['font_caption']}pt; background: transparent;")
