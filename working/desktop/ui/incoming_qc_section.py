"""Incoming QC NEM: every receipt that is Ready now, with the time the DASHBOARD has observed it Ready and a 48-hour mark.

One heading, a short honesty note, a matching count, one table and (only when needed) paging. The Ready time is what this dashboard saw
during its synchronisations, never a verified source-system transition time; receipts that were already Ready when tracking began are
counted from the first time the dashboard saw them and are marked with an asterisk. The last column opens the receipt in the source
system through a link the service built from the record's own id; it is re-checked before it is used. Read-only.
"""
from __future__ import annotations

from datetime import datetime
from typing import Callable, Mapping

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.api.incoming_models import ORIGIN_BASELINE
from desktop.api.purchase_models import LINK_UNAVAILABLE_TEXT, RECEIPT_MODEL, validate_record_link
from desktop.ui.clean import style_table
from desktop.ui.nem_delays_section import DASH, IST, LINK_COLUMN_WIDTH, as_of_text, default_opener, ist_date, link_item, order_id_at
from desktop.ui.widgets import LoadingState, Themed
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]

HEADING = "Incoming QC NEM — Ready receipts"
PAGE_SIZE = 25
HEADERS = ("Receipt", "Order / origin", "Supplier", "Products", "Scheduled date", "Ready since (observed)", "Observed in Ready", "48 hours",
           "Open in Odoo")
OPEN_COLUMN = len(HEADERS) - 1
SCHEDULED_COLUMN, SINCE_COLUMN, DURATION_COLUMN, REACHED_COLUMN = 4, 5, 6, 7
REACHED_TEXT, NOT_YET_TEXT = "Reached", "Not yet"
OPEN_TEXT = "Open in Odoo"
BASELINE_MARK = " *"
NOT_CONNECTED_TEXT = "This section is not connected to the service."
NO_BASE_TEXT = "Open in Odoo links are off: the web address of the source system is not configured on the service. Set it there and restart the service."
EMPTY_TEXT = "No Incoming QC NEM receipt is Ready right now."
OBSERVED_NOTE = ("Ready times are observed by this dashboard during synchronisation. They are not verified source-system transition times. "
                 "A receipt that was already Ready when tracking began (marked *) is counted from the first time the dashboard saw it, "
                 "so its real Ready time is unknown and may be earlier.")
BASELINE_TIP = "First seen already Ready by the dashboard: the real Ready time is unknown and may be earlier."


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


def products_text(products: tuple[str, ...], count: int) -> str:
    if not products:
        return DASH
    more = count - len(products)
    return ", ".join(products) + (f" (+{more} more)" if more > 0 else "")


class IncomingQcSection(QWidget, Themed):
    session_expired = Signal()

    def __init__(self, tokens: Tokens, api: ApiClient | None = None, runner: TaskRunner | None = None, parent: QWidget | None = None,
                 *, opener: Callable[[str], bool] = default_opener):
        super().__init__(parent)
        self._init_theme(tokens)
        self._api, self._runner, self._opener = api, runner, opener
        self.setObjectName("incoming_qc_section")
        self.setAccessibleName("Incoming QC NEM ready receipts")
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
        self.heading.setObjectName("incoming_heading")
        self.heading.setTextFormat(Qt.PlainText)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setAccessibleName("Refresh incoming receipts")
        self.refresh_button.clicked.connect(self.reload)
        top.addWidget(self.heading, 1)
        top.addWidget(self.refresh_button, 0, Qt.AlignVCenter)
        col.addLayout(top)
        self.note = QLabel(OBSERVED_NOTE)
        self.note.setObjectName("incoming_note")
        self.note.setTextFormat(Qt.PlainText)
        self.note.setWordWrap(True)
        col.addWidget(self.note)
        self.count_label = QLabel("")
        self.count_label.setObjectName("incoming_count")
        self.count_label.setTextFormat(Qt.PlainText)
        col.addWidget(self.count_label)
        self.loading_state = LoadingState("Loading…", tokens)
        self.loading_state.hide()
        col.addWidget(self.loading_state)
        self.message = QLabel("")
        self.message.setObjectName("incoming_message")
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        self.message.hide()
        col.addWidget(self.message)
        self.table = QTableWidget(0, len(HEADERS))
        self.table.setObjectName("incoming_table")
        self.table.setAccessibleName("Incoming QC NEM ready receipts")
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
            header.setSectionResizeMode(i, QHeaderView.ResizeToContents if i in (SINCE_COLUMN, DURATION_COLUMN, REACHED_COLUMN) else QHeaderView.Stretch)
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
        self._runner.submit(lambda: self._api.list_incoming_qc_ready(page=page, page_size=PAGE_SIZE),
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
        self.count_label.setText(f"{self.total:,} Ready receipt(s)  ·  {data.reached_total:,} at 48 hours or more" + (f"  ·  {as_of_text(data.as_of)}" if data.as_of else ""))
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
            baseline = o.ready_origin == ORIGIN_BASELINE
            since = ist_datetime(o.ready_since) + (BASELINE_MARK if baseline else "")
            cells = (o.number or "No number", o.purchase_order or o.origin or DASH, o.supplier or "No supplier",
                     products_text(o.products, o.product_count), ist_date(o.scheduled_date), since, duration_text(o.observed_seconds),
                     REACHED_TEXT if o.reached_48h else NOT_YET_TEXT)
            for ci, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                item.setToolTip(BASELINE_TIP if (baseline and ci == SINCE_COLUMN) else text)
                if ci == DURATION_COLUMN:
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
        """Open the receipt of this table row in the source system. The link is re-validated against the row's own record id."""
        record_id = order_id_at(self.table, row, OPEN_COLUMN)
        match = next((o for o in self.rows if o.id == record_id), None) if record_id is not None else None
        if match is None or match.link is None:
            return False
        checked = validate_record_link(match.link, match.id, self.link_base, RECEIPT_MODEL)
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
