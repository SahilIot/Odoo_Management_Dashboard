
from __future__ import annotations

from datetime import datetime
from typing import Callable, Mapping

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.api.aging_models import ORIGIN_SOURCE
from desktop.api.purchase_models import ALERT_MODEL, LINK_UNAVAILABLE_TEXT, validate_record_link
from desktop.ui.clean import style_table
from desktop.ui.nem_delays_section import DASH, IST, LINK_COLUMN_WIDTH, as_of_text, default_opener, link_item, order_id_at
from desktop.ui.widgets import LoadingState, Themed
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]

HEADING = "Incoming Quality Alert — Stage Aging"
PAGE_SIZE = 25
HEADERS = ("Alert", "Purchase order", "Receipt", "Supplier", "Product", "Current QC stage", "Stage entry date", "Days in current stage",
           "Open in Odoo")
OPEN_COLUMN = len(HEADERS) - 1
STAGE_COLUMN, ENTRY_COLUMN, DAYS_COLUMN = 5, 6, 7
OPEN_TEXT = "Open in Odoo"
STATUS_MARK = " *"
NOT_CONNECTED_TEXT = "This section is not connected to the service."
NO_BASE_TEXT = "Open in Odoo links are off: the web address of the source system is not configured on the service. Set it there and restart the service."
EMPTY_TEXT = "No Incoming Quality Alert has been in its current stage for 3 days or more."
OBSERVED_NOTE = ("Only alerts that have stayed in their current stage for 3 days (72 hours) or more are listed; Solved alerts are not. The time in the "
                 "stage is counted from the moment the alert entered that stage and restarts whenever the stage changes. A time marked * comes "
                 "from Odoo's own status time, which adds up earlier visits to the same stage, so it can be longer than the latest stay.")
STATUS_TIP = "From Odoo's status time: it adds up all earlier visits to this stage, so the latest stay may be shorter."


def ist_datetime(iso_utc: str | None) -> str:
    """'2026-12-06T08:00:00Z' -> '2026-12-06 13:30 IST' (Asia/Kolkata). Missing or unreadable -> a dash."""
    if not isinstance(iso_utc, str):
        return DASH
    try:
        return (datetime.strptime(iso_utc, "%Y-%m-%dT%H:%M:%SZ") + IST).strftime("%Y-%m-%d %H:%M") + " IST"
    except ValueError:
        return DASH


def duration_text(seconds: int) -> str:
    """'2 d 3 h' for a day or more, otherwise '5 h 10 m'. Never negative."""
    minutes = max(0, int(seconds)) // 60
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    return f"{days} d {hours} h" if days else f"{hours} h {mins} m"


class StageAgingSection(QWidget, Themed):
    session_expired = Signal()

    def __init__(self, tokens: Tokens, api: ApiClient | None = None, runner: TaskRunner | None = None, parent: QWidget | None = None,
                 *, opener: Callable[[str], bool] = default_opener):
        super().__init__(parent)
        self._init_theme(tokens)
        self._api, self._runner, self._opener = api, runner, opener
        self.setObjectName("stage_aging_section")
        self.setAccessibleName("Incoming Quality Alert stage aging")
        self.loaded = False
        self.loading = False
        self.requests_started = 0
        self.page = 1
        self.pages = 1
        self.total = 0
        self.rows: tuple = ()
        self.link_base: str | None = None
        self._generation = 0

        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(10)
        top = QHBoxLayout()
        self.heading = QLabel(HEADING)
        self.heading.setObjectName("aging_heading")
        self.heading.setTextFormat(Qt.PlainText)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setAccessibleName("Refresh stage aging")
        self.refresh_button.clicked.connect(self.reload)
        top.addWidget(self.heading, 1)
        top.addWidget(self.refresh_button, 0, Qt.AlignVCenter)
        col.addLayout(top)
        self.note = QLabel(OBSERVED_NOTE)
        self.note.setObjectName("aging_note")
        self.note.setTextFormat(Qt.PlainText)
        self.note.setWordWrap(True)
        col.addWidget(self.note)
        self.count_label = QLabel("")
        self.count_label.setObjectName("aging_count")
        self.count_label.setTextFormat(Qt.PlainText)
        col.addWidget(self.count_label)
        self.loading_state = LoadingState("Loading…", tokens)
        self.loading_state.hide()
        col.addWidget(self.loading_state)
        self.message = QLabel("")
        self.message.setObjectName("aging_message")
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        self.message.hide()
        col.addWidget(self.message)
        self.table = QTableWidget(0, len(HEADERS))
        self.table.setObjectName("aging_table")
        self.table.setAccessibleName("Incoming Quality Alert stage aging")
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        # Same layout rules as the Purchase table: no sideways scrolling, text columns share the width (cut with "…", full text as a
        # tooltip), the duration fits its text and the link column keeps a fixed width so it can never be pushed out of sight.
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        for i in range(len(HEADERS) - 1):
            header.setSectionResizeMode(i, QHeaderView.ResizeToContents if i in (1, STAGE_COLUMN, ENTRY_COLUMN, DAYS_COLUMN) else QHeaderView.Stretch)
        header.setSectionResizeMode(OPEN_COLUMN, QHeaderView.Fixed)
        self.table.setColumnWidth(OPEN_COLUMN, LINK_COLUMN_WIDTH)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setTextElideMode(Qt.ElideRight)
        self.table.setWordWrap(False)
        self.table.setMinimumHeight(260)
        self.table.cellClicked.connect(self._cell_clicked)
        col.addWidget(self.table)
        self.paging = QWidget()
        paging = QHBoxLayout(self.paging)
        paging.setContentsMargins(0, 0, 0, 0)
        self.page_label = QLabel("")
        self.page_label.setTextFormat(Qt.PlainText)
        self.prev_button = QPushButton("Previous")
        self.next_button = QPushButton("Next")
        self.prev_button.clicked.connect(lambda: self._go(self.page - 1))
        self.next_button.clicked.connect(lambda: self._go(self.page + 1))
        paging.addWidget(self.page_label, 1)
        paging.addWidget(self.prev_button)
        paging.addWidget(self.next_button)
        self.paging.hide()
        col.addWidget(self.paging)
        self._restyle()
        if api is None or runner is None:
            self.count_label.setText(NOT_CONNECTED_TEXT)
            self.refresh_button.setEnabled(False)

    # ---- page interface ------------------------------------------------------------------------------------------------------
    @property
    def connected(self) -> bool:
        return self._api is not None and self._runner is not None

    def ensure_loaded(self) -> None:
        if self.connected and not self.loaded and not self.loading and self.requests_started == 0:
            self.reload()

    def invalidate(self) -> None:
        self._generation += 1
        self.loading = False
        self.loading_state.stop()
        self.loading_state.hide()
        if self.connected:
            self.refresh_button.setEnabled(True)

    def reload(self) -> None:
        if not self.connected:
            return
        self.page = 1
        self._request()

    def _request(self) -> None:
        self._generation += 1
        generation, page = self._generation, self.page
        self.loading = True
        self.requests_started += 1
        self.refresh_button.setEnabled(False)
        self.loading_state.show()
        self.loading_state.start()
        self._runner.submit(lambda: self._api.list_incoming_qc_aging(page=page, page_size=PAGE_SIZE),
                            lambda data: self._ok(generation, data), lambda exc: self._failed(generation, exc))

    def _finish(self) -> None:
        self.loading = False
        self.loaded = True
        self.refresh_button.setEnabled(True)
        self.loading_state.stop()
        self.loading_state.hide()

    def _ok(self, generation: int, data) -> None:
        if generation != self._generation:
            return
        self._finish()
        self.rows, self.total, self.pages, self.link_base = data.items, data.total, max(1, data.pages), data.link.base
        self.page = min(max(1, data.page), self.pages)
        self.message.hide()
        self._fill()
        self.count_label.setText(f"{self.total:,} alert(s) in their current stage for 3 days or more" + (f"  ·  {as_of_text(data.as_of)}" if data.as_of else ""))
        if not data.items:
            self.message.setText(EMPTY_TEXT)
            self.message.show()
        elif data.link.base is None:
            self.message.setText(NO_BASE_TEXT)
            self.message.show()
        self.table.setVisible(bool(data.items))
        self._set_paging()

    def _failed(self, generation: int, exc: BaseException) -> None:
        if generation != self._generation:
            return
        self._finish()
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
            return
        self.rows, self.total = (), 0
        self.table.setRowCount(0)
        self.table.hide()
        self.count_label.setText("")
        self.message.setText("Error: " + (exc.message if isinstance(exc, ApiError) else "Something went wrong.") + " Use Refresh to try again.")
        self.message.show()
        self.paging.hide()

    def _fill(self) -> None:
        t = self.table
        t.setRowCount(len(self.rows))
        for r, o in enumerate(self.rows):
            from_odoo = o.entry_origin == ORIGIN_SOURCE
            cells = (o.alert or DASH, o.purchase_order or DASH, o.receipt or DASH, o.supplier or DASH, o.product or DASH, o.stage,
                     ist_datetime(o.stage_entry), duration_text(o.seconds_in_stage) + (STATUS_MARK if from_odoo else ""))
            for ci, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                item.setToolTip(STATUS_TIP if (from_odoo and ci == DAYS_COLUMN) else text)
                if ci == DAYS_COLUMN:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                t.setItem(r, ci, item)
            if o.link is not None:
                t.setItem(r, OPEN_COLUMN, link_item(OPEN_TEXT, o.id, self.tokens))
            else:
                unavailable = QTableWidgetItem("Link off")
                unavailable.setFlags(unavailable.flags() & ~Qt.ItemIsEditable)
                unavailable.setToolTip(NO_BASE_TEXT if self.link_base is None else LINK_UNAVAILABLE_TEXT)
                t.setItem(r, OPEN_COLUMN, unavailable)
        t.resizeRowsToContents()

    # ---- the link ------------------------------------------------------------------------------------------------------------------
    def _cell_clicked(self, row: int, column: int) -> None:
        if column == OPEN_COLUMN:
            self.open_row(row)

    def open_row(self, row: int) -> bool:
        """Open the alert of this table row in the source system. The link is re-validated against the row's own record id."""
        record_id = order_id_at(self.table, row, OPEN_COLUMN)
        match = next((o for o in self.rows if o.id == record_id), None) if record_id is not None else None
        if match is None or match.link is None:
            return False
        checked = validate_record_link(match.link, match.id, self.link_base, ALERT_MODEL)
        return bool(self._opener(checked)) if checked is not None else False

    # ---- paging --------------------------------------------------------------------------------------------------------------------
    def _go(self, page: int) -> None:
        if 1 <= page <= self.pages and page != self.page and self.connected:
            self.page = page
            self._request()

    def _set_paging(self) -> None:
        self.paging.setVisible(self.pages > 1)
        self.page_label.setText(f"Page {self.page:,} of {self.pages:,}")
        self.prev_button.setEnabled(self.page > 1)
        self.next_button.setEnabled(self.page < self.pages)

    def _restyle(self) -> None:
        t = self.tokens
        self.heading.setStyleSheet(f"color: {t['text']}; font-size: {t['font_subtitle']}pt; font-weight: {t['weight_semibold']}; background: transparent;")
        for label in (self.note, self.count_label, self.page_label, self.message):
            label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;")
        style_table(self.table, t)
