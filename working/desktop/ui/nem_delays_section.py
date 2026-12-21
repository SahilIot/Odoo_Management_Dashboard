"""PO Receipt NEM - Delayed Orders: one heading, a matching count, one table and (only when needed) paging.

Every PO Receipts NEM receipt whose Odoo Delay Count is 5 or more, highest first. The Delay Count is the stored Odoo number, never
calculated here. The last column opens the receipt record in the source system through a link the service built from the record's own id;
it is re-checked before it is used. Read-only.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable, Mapping

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QFont
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.api.purchase_models import LINK_UNAVAILABLE_TEXT, RECEIPT_MODEL, validate_record_link
from desktop.ui.clean import style_table
from desktop.ui.widgets import LoadingState, Themed
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]

DASH = "—"
IST = timedelta(hours=5, minutes=30)
LINK_HINT = "Open this receipt in the source system."


def default_opener(url: str) -> bool:
    return QDesktopServices.openUrl(QUrl(url))


def ist_date(iso_utc: str | None) -> str:
    """'2026-12-06T08:00:00Z' -> '2026-12-06' as the calendar date in Asia/Kolkata. Missing or unreadable -> a dash."""
    if not isinstance(iso_utc, str):
        return DASH
    try:
        return (datetime.strptime(iso_utc, "%Y-%m-%dT%H:%M:%SZ") + IST).date().isoformat()
    except ValueError:
        return DASH


def as_of_text(as_of: str | None) -> str:
    if not as_of:
        return "Never synchronised"
    try:
        return "Cached data as of " + datetime.strptime(as_of, "%Y-%m-%dT%H:%M:%SZ").strftime("%Y-%m-%d %H:%M") + " UTC"
    except ValueError:
        return "Cached data (time unreadable)"


def link_item(text: str, record_id: int, tokens: Tokens) -> QTableWidgetItem:
    """A table cell that looks and behaves like a link: underlined, in the accent colour, carrying the record id."""
    item = QTableWidgetItem(text)
    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
    font = QFont(item.font())
    font.setUnderline(True)
    item.setFont(font)
    item.setForeground(QBrush(QColor(str(tokens["accent"]))))
    item.setData(Qt.UserRole, int(record_id))
    item.setToolTip(LINK_HINT)
    return item


def order_id_at(table, row: int, column: int = 0) -> int | None:
    item = table.item(row, column)
    value = item.data(Qt.UserRole) if item is not None else None
    return value if type(value) is int and value > 0 else None

HEADING = "PO Receipt NEM — Delayed Orders"
PAGE_SIZE = 25
HEADERS = ("Receipt / Order", "Supplier", "Delay Count", "Receipt status", "Scheduled date", "Purchase order", "Responsible", "Open in Odoo")
OPEN_COLUMN = len(HEADERS) - 1
DELAY_COLUMN = 2
LINK_COLUMN_WIDTH = 130
OPEN_TEXT = "Open in Odoo"
NOT_CONNECTED_TEXT = "This section is not connected to the service."
NO_BASE_TEXT = "Open in Odoo links are off: the web address of the source system is not configured on the service. Set it there and restart the service."
EMPTY_TEXT = "No Ready PO Receipts NEM receipt has a Delay Count of 5 or more."


class NemDelaysSection(QWidget, Themed):
    session_expired = Signal()

    def __init__(self, tokens: Tokens, api: ApiClient | None = None, runner: TaskRunner | None = None, parent: QWidget | None = None,
                 *, opener: Callable[[str], bool] = default_opener):
        super().__init__(parent)
        self._init_theme(tokens)
        self._api, self._runner, self._opener = api, runner, opener
        self.setObjectName("nem_delays_section")
        self.setAccessibleName("PO Receipt NEM delayed orders")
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
        self.heading.setObjectName("nem_heading")
        self.heading.setTextFormat(Qt.PlainText)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setAccessibleName("Refresh delayed orders")
        self.refresh_button.clicked.connect(self.reload)
        top.addWidget(self.heading, 1)
        top.addWidget(self.refresh_button, 0, Qt.AlignVCenter)
        col.addLayout(top)
        self.count_label = QLabel("")
        self.count_label.setObjectName("nem_count")
        self.count_label.setTextFormat(Qt.PlainText)
        col.addWidget(self.count_label)
        self.loading_state = LoadingState("Loading…", tokens)
        self.loading_state.hide()
        col.addWidget(self.loading_state)
        self.message = QLabel("")
        self.message.setObjectName("nem_message")
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        self.message.hide()
        col.addWidget(self.message)
        self.table = QTableWidget(0, len(HEADERS))
        self.table.setObjectName("nem_table")
        self.table.setAccessibleName("PO Receipt NEM delayed orders")
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        # Every column always fits the window: the sideways scroll bar is off, the text columns share the width (long text is cut with
        # "…" and shown in full as a tooltip), and the link column keeps a fixed width so it can never be pushed out of sight.
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        for i in range(len(HEADERS) - 1):
            header.setSectionResizeMode(i, QHeaderView.ResizeToContents if i == DELAY_COLUMN else QHeaderView.Stretch)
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
        self.paging.hide()                                       # paging is shown only when there is more than one page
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
        self._runner.submit(lambda: self._api.list_nem_delays(page=page, page_size=PAGE_SIZE),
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
        self.count_label.setText(f"{self.total:,} matching receipt(s)" + (f"  ·  {as_of_text(data.as_of)}" if data.as_of else ""))
        if data.truncated:
            self.message.setText("The cache holds only the first part of the receipts, so some may be missing.")
            self.message.show()
        if not data.items:
            self.message.setText(EMPTY_TEXT)
            self.message.show()
        elif data.link.base is None:
            self.message.setText(NO_BASE_TEXT)                      # say why no row has a link, instead of showing nothing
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
            cells = (o.number or "No number", o.supplier or "No supplier", f"{o.delay_count:,}", o.state_label, ist_date(o.scheduled_date),
                     o.purchase_order or DASH, o.responsible or "Not assigned")
            for ci, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                item.setToolTip(text)
                if ci == 2:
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

    # ---- paging ----------------------------------------------------------------------------------------------------------------------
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
        self.count_label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;")
        self.page_label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;")
        self.message.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;")
        style_table(self.table, t)
