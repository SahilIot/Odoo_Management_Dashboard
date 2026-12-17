"""Supplier analysis section of Purchase Analytics (Stage 7B.2).

Shows, from the cached data only, which suppliers have the most OPEN purchase orders (every order that is not done or cancelled), how
many open orders each has, the amounts on those open orders kept separate per currency, and the plain counts a manager may want to look
at (confirmed, draft / RFQ, awaiting approval, expected date passed). Selecting a supplier lists its open orders.

Honesty rules (all enforced by tests): the section covers open orders only and says so; its values are the amounts on open orders, never
"total spend"; receipt status is unknown, so nothing is called late, undelivered or unreceived; currencies are never added together and
orders without an amount are counted separately and never added to a total; ranking is by open-order count exactly as the service returns
it, with no score and no judgement of a supplier's performance; the chart shows the current page only; orders without a supplier are shown
but cannot be selected (the service has no filter for them). A response that arrives after a newer request has been made is ignored
(generation guards, one for the ranking and one for the inspected supplier's orders).

All data comes from two read-only (GET) calls, answered from the cache: ``list_intelligence_suppliers`` and ``list_purchases``.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Mapping

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.ui.attention_section import DASH, as_of_text, incomplete_text, ist_date
from desktop.ui.charts import HBarList
from desktop.ui.responsive import GRID_GAP, KPI_MIN_WIDTH, ResponsiveGrid, kpi_columns
from desktop.ui.widgets import EmptyState, KpiCard, LoadingState, Panel, StateBanner, Themed
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]

PAGE_SIZE = 25                 # suppliers per page
ORDERS_PAGE_SIZE = 25          # orders per page in the inspection list
NO_SUPPLIER_NAME = "No supplier recorded"
UNKNOWN_CURRENCY_NAME = "Unknown currency"

OPEN_ONLY_NOTE = ("Supplier analysis covers open purchase orders only: every order that is not done or cancelled. Values are the amounts on "
                  "those open orders. They are not total or historical supplier spend.")
RECEIPT_NOTE = ("Receipt status is unknown: receipts are not read, so a confirmed open order may already have been delivered and an expected "
                "date that has passed does not mean the goods have not arrived. Orders are not labelled late or undelivered.")
RANK_NOTE = ("Ranked by number of open purchase orders, then by supplier name, exactly as the service returns them. This is not a risk score "
             "and says nothing about a supplier's performance. Confirmed, draft / RFQ and awaiting approval counts need not add up to the "
             "open total: orders in other statuses are only in the open total.")
CHART_TITLE = "Open orders per supplier (current page only)"
CHART_NOTE = "Current page only: these bars show the suppliers listed in the table below on this page, not all suppliers."
NOT_CONNECTED_TEXT = "This section is not connected to the service."
NO_SUPPLIER_HINT = "Orders without a supplier cannot be listed here: the service has no filter for them."
SELECT_HINT_TITLE = "No supplier selected"
SELECT_HINT_TEXT = "Select a supplier in the table above (click it, or press Enter on it) to list its open purchase orders."
RANK_HEADERS = ("#", "Supplier", "Open orders", "Confirmed", "Draft / RFQ", "Awaiting approval", "Expected date passed (receipt unknown)",
                "Open order amounts by currency")
ORDER_HEADERS = ("Order", "Order date (IST)", "Expected date (IST)", "Buyer", "Status", "Amount")
KPI_TITLES = ("Suppliers with open orders", "Open purchase orders", "Open orders without a supplier")
KPI_SUPPORT = ("Orders with no supplier are not counted", "Not done or cancelled", "Shown in the table, cannot be listed")
NUMERIC_COLUMNS = frozenset({0, 2, 3, 4, 5, 6})


def format_amount(total: object) -> str:
    """'1234.5' -> '1,234.50'. Anything that is not a finite number becomes a dash. Nothing is converted between currencies."""
    try:
        value = Decimal(total) if isinstance(total, str) else None
    except InvalidOperation:
        value = None
    if value is None or not value.is_finite():
        return DASH
    return f"{value:,.2f}"


def currency_line(money) -> str:
    """One currency of one supplier. Orders without an amount are counted separately and never added to the total."""
    name = money.currency or UNKNOWN_CURRENCY_NAME
    if money.orders > 0:
        line = f"{name} {format_amount(money.total)} ({money.orders:,} order(s))"
    else:
        line = f"{name}: no amount recorded"
    if money.orders_without_amount:
        line += f"; {money.orders_without_amount:,} order(s) without an amount, not in the total"
    return line


def amount_text(row) -> str:
    if row.amount_total is None:
        return "No amount"
    amount = format_amount(row.amount_total)
    return f"{row.currency} {amount}" if row.currency else f"{amount} (no currency recorded)"


def _plain(text: str = "", name: str = "") -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    if name:
        label.setObjectName(name)
    return label


def _make_table(headers: tuple[str, ...], name: str, accessible: str, stretch_last: bool = True) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setObjectName(name)
    table.setAccessibleName(accessible)
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.setWordWrap(True)
    table.setMinimumHeight(200)
    table.setMinimumWidth(0)
    table.verticalHeader().setVisible(False)
    header = table.horizontalHeader()
    header.setStretchLastSection(stretch_last)
    for i in range(len(headers) - 1):
        header.setSectionResizeMode(i, QHeaderView.ResizeToContents)
    return table


class SupplierSection(QWidget, Themed):
    session_expired = Signal()

    def __init__(self, tokens: Tokens, api: ApiClient | None = None, runner: TaskRunner | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self._api, self._runner = api, runner
        self.setObjectName("supplier_section")
        self.setAccessibleName("Supplier analysis")
        self.loaded = False
        self.loading = False
        self.requests_started = 0
        self.page = 1
        self.pages = 1
        self.total_groups = 0
        self.rows: list = []                          # SupplierRow objects of the page shown, in table order
        self.selected: dict | None = None             # {"id", "name", "open_orders"} of the inspected supplier
        self.orders_page = 1
        self.orders_pages = 1
        self.orders_total = 0
        self._has_ranking = False
        self._has_orders = False
        self._meta = None
        self._rank_generation = 0
        self._orders_generation = 0

        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(16)

        top = QHBoxLayout()
        self.status_label = _plain("", "supplier_status")
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setAccessibleName("Refresh supplier analysis")
        self.refresh_button.clicked.connect(self.reload)
        top.addWidget(self.status_label, 1)
        top.addWidget(self.refresh_button, 0, Qt.AlignTop)
        col.addLayout(top)

        self.banners = QVBoxLayout()
        self.banners.setSpacing(8)
        col.addLayout(self.banners)
        self.notes = [StateBanner("info", OPEN_ONLY_NOTE, tokens), StateBanner("info", RECEIPT_NOTE, tokens)]
        for n in self.notes:
            col.addWidget(n)

        self.loading_state = LoadingState("Loading supplier analysis…", tokens)
        self.loading_state.hide()
        col.addWidget(self.loading_state)

        self.cards: dict[str, KpiCard] = {}
        for key, title, support in zip(("suppliers", "open_orders", "without_supplier"), KPI_TITLES, KPI_SUPPORT):
            self.cards[key] = KpiCard(title, DASH, tokens, support)
        self.kpi_grid = ResponsiveGrid(kpi_columns, KPI_MIN_WIDTH, GRID_GAP)
        self.kpi_grid.set_widgets(list(self.cards.values()))
        col.addWidget(self.kpi_grid)

        # ---- chart (current page only) ----
        self.chart_panel = Panel(CHART_TITLE, tokens, CHART_NOTE)
        self.chart = HBarList(tokens, [], "accent")
        self.chart.setObjectName("supplier_chart")
        self.chart_message = _plain("", "chart_message")
        self.chart_message.hide()
        self.chart_panel.body.addWidget(self.chart)
        self.chart_panel.body.addWidget(self.chart_message)
        col.addWidget(self.chart_panel)

        self.ranking_panel = Panel("Suppliers ranked by open purchase orders", tokens, RANK_NOTE)
        self.rank_message = _plain("", "rank_message")
        self.rank_message.hide()
        self.table = _make_table(RANK_HEADERS, "supplier_table", "Suppliers ranked by open purchase orders")
        self.table.cellClicked.connect(self._row_activated)
        self.table.itemActivated.connect(lambda item: self._row_activated(item.row(), item.column()))
        self.table.itemSelectionChanged.connect(self._sync_inspect_button)
        self.rank_empty = EmptyState("No open purchase orders", "", tokens)
        self.rank_empty.hide()
        self.inspect_button = QPushButton("Show open orders of the selected supplier")
        self.inspect_button.setAccessibleName("Show open orders of the selected supplier")
        self.inspect_button.setEnabled(False)
        self.inspect_button.clicked.connect(self._inspect_current_row)
        self.rank_hint = _plain("", "rank_hint")
        self.rank_hint.hide()
        self.prev_button = QPushButton("Previous")
        self.next_button = QPushButton("Next")
        self.page_label = _plain(DASH, "supplier_page_label")
        self.prev_button.clicked.connect(lambda: self._go(self.page - 1))
        self.next_button.clicked.connect(lambda: self._go(self.page + 1))
        paging = QHBoxLayout()
        paging.addWidget(self.page_label, 1)
        paging.addWidget(self.prev_button)
        paging.addWidget(self.next_button)
        actions = QHBoxLayout()
        actions.addWidget(self.inspect_button, 0, Qt.AlignLeft)
        actions.addStretch(1)
        self.ranking_panel.body.addLayout(paging)
        self.ranking_panel.body.addWidget(self.rank_message)
        self.ranking_panel.body.addWidget(self.table)
        self.ranking_panel.body.addWidget(self.rank_empty)
        self.ranking_panel.body.addLayout(actions)
        self.ranking_panel.body.addWidget(self.rank_hint)
        col.addWidget(self.ranking_panel)

        # ---- inspection ----
        self.orders_panel = Panel("Open purchase orders of the selected supplier", tokens,
                                  "Open orders only, newest order date first, from the cached data. Amounts stay in their own currency.")
        self.orders_title = _plain("", "orders_title")
        self.orders_title.hide()
        self.orders_note = _plain("", "orders_note")
        self.orders_note.hide()
        self.orders_message = _plain("", "orders_message")
        self.orders_message.hide()
        self.orders_loading = _plain("Loading orders…", "orders_loading")
        self.orders_loading.hide()
        self.orders_table = _make_table(ORDER_HEADERS, "supplier_orders_table", "Open purchase orders of the selected supplier", False)
        self.orders_table.cellClicked.connect(self._po_clicked)
        self.orders_table.hide()
        self.orders_empty = EmptyState(SELECT_HINT_TITLE, SELECT_HINT_TEXT, tokens)
        self.orders_prev = QPushButton("Previous")
        self.orders_next = QPushButton("Next")
        self.orders_page_label = _plain(DASH, "orders_page_label")
        self.orders_prev.clicked.connect(lambda: self._go_orders(self.orders_page - 1))
        self.orders_next.clicked.connect(lambda: self._go_orders(self.orders_page + 1))
        opaging = QHBoxLayout()
        opaging.addWidget(self.orders_page_label, 1)
        opaging.addWidget(self.orders_prev)
        opaging.addWidget(self.orders_next)
        for w in (self.orders_title, self.orders_note):
            self.orders_panel.body.addWidget(w)
        self.orders_panel.body.addLayout(opaging)
        for w in (self.orders_message, self.orders_loading, self.orders_table, self.orders_empty):
            self.orders_panel.body.addWidget(w)
        col.addWidget(self.orders_panel)

        self._set_paging()
        self._set_orders_paging()
        self._restyle()
        if api is None or runner is None:
            self.status_label.setText(NOT_CONNECTED_TEXT)
            self.refresh_button.setEnabled(False)

    # ---- page interface -----------------------------------------------------------------------------------------------------
    @property
    def connected(self) -> bool:
        return self._api is not None and self._runner is not None

    def ensure_loaded(self) -> None:
        """Called whenever the section is shown: only the first call loads."""
        if self.connected and not self.loaded and not self.loading and self.requests_started == 0:
            self.reload()

    def invalidate(self) -> None:
        """Forget in-flight answers (for example after sign-out)."""
        self._rank_generation += 1
        self._orders_generation += 1
        self.loading = False
        self.loading_state.stop()
        self.loading_state.hide()
        self.orders_loading.hide()
        if self.connected:
            self.refresh_button.setEnabled(True)

    def _po_clicked(self, row: int, column: int) -> None:
        """A click on the order number opens the order's detail window."""
        if column != 0:
            return
        from desktop.ui.purchase_detail import order_id_at, show_purchase_detail
        order_id = order_id_at(self.orders_table, row)
        if order_id is not None:
            show_purchase_detail(self, order_id)


    # ---- ranking -------------------------------------------------------------------------------------------------------------
    def reload(self) -> None:
        """Refresh: reload the ranking page and, when a supplier is selected, its orders (from the first page)."""
        if not self.connected:
            return
        self._request_ranking()
        if self.selected is not None:
            self.orders_page = 1
            self._inspect()

    def _request_ranking(self) -> None:
        self._rank_generation += 1
        generation, page = self._rank_generation, self.page
        self.loading = True
        self.requests_started += 1
        self.refresh_button.setEnabled(False)
        self.status_label.setText("Loading…")
        self.loading_state.show()
        self.loading_state.start()
        self._set_paging(busy=True)
        self._runner.submit(lambda: self._api.list_intelligence_suppliers(page=page, page_size=PAGE_SIZE),
                            lambda data: self._ranking_ok(generation, data), lambda exc: self._ranking_failed(generation, exc))

    def _settle(self) -> None:
        self.loading = False
        self.loaded = True
        self.loading_state.stop()
        self.loading_state.hide()
        self.refresh_button.setEnabled(True)

    def _ranking_ok(self, generation: int, data) -> None:
        if generation != self._rank_generation:
            return
        self._apply_meta(data.meta)
        self.cards["suppliers"].set_value(f"{data.total_suppliers:,}", KPI_SUPPORT[0], "info" if data.total_suppliers else "normal")
        self.cards["open_orders"].set_value(f"{data.open_orders:,}", KPI_SUPPORT[1], "info" if data.open_orders else "normal")
        self.cards["without_supplier"].set_value(f"{data.open_orders_without_supplier:,}", KPI_SUPPORT[2],
                                                 "warning" if data.open_orders_without_supplier else "normal")
        self._has_ranking = True
        self.total_groups, self.pages = data.page.total, max(1, data.page.pages)
        self.page = min(max(1, data.page.page), self.pages)
        self.rows = list(data.items)
        self.rank_message.hide()
        self.chart_message.hide()
        self._fill_ranking()
        if self.selected is not None:                     # keep the expected count in step with the newest ranking
            for r in self.rows:
                if r.supplier_id == self.selected["id"]:
                    self.selected["open_orders"] = r.open_orders
        if not self.rows:
            self.rank_empty.title_label.setText("No open purchase orders")
            self.rank_empty.text_label.setText("The cached data has no open purchase orders.")
            self.rank_empty.show()
            self.table.hide()
            self.chart.set_items([])
            self.chart.hide()
            self.chart_message.setText("There are no suppliers on this page to chart.")
            self.chart_message.show()
        else:
            self.rank_empty.hide()
            self.table.show()
            self.chart.show()
            self.chart.set_items([(r.name or NO_SUPPLIER_NAME, r.open_orders, "accent" if r.supplier_id is not None else "neutral")
                                  for r in self.rows])
        self._set_paging()
        self._settle()
        self._update_status()

    def _ranking_failed(self, generation: int, exc: BaseException) -> None:
        if generation != self._rank_generation:
            return
        self._settle()
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
            return
        for card in self.cards.values():
            card.set_value(DASH, "Could not be loaded", "neutral")
        self.rows = []
        self._has_ranking = False
        self.total_groups = 0
        self._fill_ranking()
        self.table.hide()
        self.rank_empty.hide()
        self.chart.set_items([])
        self.chart.hide()
        text = "Error: " + self._error_text(exc) + " Use Refresh to try again."
        self.rank_message.setText(text)
        self.rank_message.show()
        self.chart_message.setText(text)
        self.chart_message.show()
        self._set_paging()
        self.status_label.setText("Error: " + self._error_text(exc))

    def _fill_ranking(self) -> None:
        t = self.table
        t.clearSelection()
        t.setRowCount(len(self.rows))
        for row, r in enumerate(self.rows):
            lines = "\n".join(currency_line(m) for m in r.currency_totals) or "No amounts"
            cells = [f"{r.rank:,}", r.name or NO_SUPPLIER_NAME, f"{r.open_orders:,}", f"{r.confirmed_open_orders:,}", f"{r.draft_orders:,}",
                     f"{r.pending_approval_orders:,}", f"{r.expected_date_passed_orders:,}", lines]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                flags = item.flags() & ~Qt.ItemIsEditable
                if r.supplier_id is None:
                    flags &= ~Qt.ItemIsSelectable           # shown, but it cannot be inspected
                    item.setToolTip(NO_SUPPLIER_HINT)
                item.setFlags(flags)
                if c in NUMERIC_COLUMNS:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                t.setItem(row, c, item)
        t.resizeRowsToContents()
        if self.selected is not None:
            for row, r in enumerate(self.rows):
                if r.supplier_id == self.selected["id"]:
                    t.selectRow(row)
        self._sync_inspect_button()

    def _go(self, page: int) -> None:
        if self.connected and 1 <= page <= self.pages and page != self.page:
            self.page = page
            self._request_ranking()

    def _set_paging(self, busy: bool = False) -> None:
        self.page_label.setText(f"Page {self.page:,} of {self.pages:,}  |  {self.total_groups:,} supplier row(s)" if self._has_ranking else DASH)
        self.prev_button.setEnabled(not busy and self.page > 1)
        self.next_button.setEnabled(not busy and self.page < self.pages)

    # ---- selecting a supplier -------------------------------------------------------------------------------------------------
    def _sync_inspect_button(self) -> None:
        self.inspect_button.setEnabled(self.connected and self._selected_row() is not None)

    def _selected_row(self):
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        index = rows[0].row()
        return self.rows[index] if 0 <= index < len(self.rows) and self.rows[index].supplier_id is not None else None

    def _inspect_current_row(self) -> None:
        r = self._selected_row()
        if r is not None:
            self.select_supplier(r.supplier_id)

    def _row_activated(self, row: int, _column: int = 0) -> None:
        if not (0 <= row < len(self.rows)):
            return
        r = self.rows[row]
        if r.supplier_id is None:
            self.rank_hint.setText(NO_SUPPLIER_HINT)
            self.rank_hint.show()
            return
        self.rank_hint.hide()
        self.select_supplier(r.supplier_id)

    def select_supplier(self, supplier_id: int) -> None:
        """Inspect a supplier shown on the current page. Orders without a supplier cannot be inspected."""
        row = next((r for r in self.rows if r.supplier_id == supplier_id), None)
        if row is None or supplier_id is None or not self.connected:
            return
        self.selected = {"id": supplier_id, "name": row.name or NO_SUPPLIER_NAME, "open_orders": row.open_orders}
        self.orders_page = 1
        self._inspect()

    # ---- inspection ------------------------------------------------------------------------------------------------------------
    def _inspect(self) -> None:
        if not self.connected or self.selected is None:
            return
        self._orders_generation += 1
        generation, sid, page = self._orders_generation, self.selected["id"], self.orders_page
        self.orders_title.setText("Open purchase orders of " + self.selected["name"])
        self.orders_title.show()
        self.orders_note.hide()
        self.orders_message.hide()
        self.orders_empty.hide()
        self.orders_loading.show()
        self._set_orders_paging(busy=True)
        self._runner.submit(lambda: self._api.list_purchases(group="open", supplier_id=sid, page=page, page_size=ORDERS_PAGE_SIZE),
                            lambda data: self._orders_ok(generation, data), lambda exc: self._orders_failed(generation, exc))

    def _orders_ok(self, generation: int, listing) -> None:
        if generation != self._orders_generation or self.selected is None:
            return
        self.orders_loading.hide()
        self.orders_message.hide()
        self._has_orders = True
        self.orders_total, self.orders_pages = listing.total, max(1, listing.pages)
        self.orders_page = min(max(1, listing.page), self.orders_pages)
        notes = []
        if listing.total != self.selected["open_orders"]:
            notes.append(f"This list has {listing.total:,} open order(s) but the ranking showed {self.selected['open_orders']:,}. The cache "
                         "may have refreshed between the two requests. Use Refresh to reload both.")
        if listing.truncated:
            notes.append(f"The record limit ({listing.record_limit:,}) was reached, so some orders are not included.")
        self.orders_note.setText(" ".join(notes))
        self.orders_note.setVisible(bool(notes))
        t = self.orders_table
        t.setRowCount(len(listing.items))
        for row, o in enumerate(listing.items):
            cells = [o.number or "No number", ist_date(o.order_date), ist_date(o.expected_arrival),
                     o.responsible or "Not assigned", o.state_label, amount_text(o)]
            for c, text in enumerate(cells):
                if c == 0:
                    from desktop.ui.purchase_detail import link_item
                    t.setItem(row, 0, link_item(text, o.id, self.tokens))
                    continue
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                if c == len(cells) - 1:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                t.setItem(row, c, item)
        t.resizeRowsToContents()
        if listing.items:
            self.orders_empty.hide()
            t.show()
        else:
            t.hide()
            self.orders_empty.title_label.setText("No open purchase orders")
            self.orders_empty.text_label.setText("No open purchase orders were returned for this supplier in the cached data.")
            self.orders_empty.show()
        self._set_orders_paging()

    def _orders_failed(self, generation: int, exc: BaseException) -> None:
        if generation != self._orders_generation:
            return
        self.orders_loading.hide()
        if isinstance(exc, SessionExpired):
            self._set_orders_paging()
            self.session_expired.emit()
            return
        self._has_orders = False
        self.orders_total = 0
        self.orders_table.setRowCount(0)
        self.orders_table.hide()
        self.orders_empty.hide()
        self.orders_note.hide()
        self.orders_message.setText("Error: " + self._error_text(exc) + " Use Refresh to try again.")
        self.orders_message.show()
        self._set_orders_paging()

    def _go_orders(self, page: int) -> None:
        if self.connected and self.selected is not None and 1 <= page <= self.orders_pages and page != self.orders_page:
            self.orders_page = page
            self._inspect()

    def _set_orders_paging(self, busy: bool = False) -> None:
        self.orders_page_label.setText(f"Page {self.orders_page:,} of {self.orders_pages:,}  |  {self.orders_total:,} open order(s)"
                                       if self._has_orders else DASH)
        self.orders_prev.setEnabled(not busy and self._has_orders and self.orders_page > 1)
        self.orders_next.setEnabled(not busy and self._has_orders and self.orders_page < self.orders_pages)

    # ---- banners and status ----------------------------------------------------------------------------------------------------
    def _clear_banners(self) -> None:
        while self.banners.count():
            item = self.banners.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def _apply_meta(self, meta) -> None:
        self._meta = meta
        self._clear_banners()
        if meta.stale:
            self.banners.addWidget(StateBanner("stale", "The cache could not be refreshed, so an older cached copy is shown. "
                                               "Figures may be out of date.", self.tokens))
        others = [r for r in meta.incomplete_reasons if not (meta.stale and r == "stale_cache_database_unavailable")]
        if others:
            reasons = "; ".join(incomplete_text(r, meta.record_limit) for r in others)
            self.banners.addWidget(StateBanner("partial", "The data may be incomplete: " + reasons + ".", self.tokens))

    def _update_status(self) -> None:
        self.status_label.setText(as_of_text(self._meta.as_of) if self._meta is not None else "")

    @staticmethod
    def _error_text(exc: BaseException) -> str:
        return exc.message if isinstance(exc, ApiError) else "Something went wrong."

    # ---- theme -------------------------------------------------------------------------------------------------------------------
    def _restyle(self) -> None:
        t = self.tokens
        self.chart.set_tokens(t)
        secondary = f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;"
        for label in (self.status_label, self.page_label, self.orders_page_label, self.orders_note, self.orders_loading, self.rank_hint):
            label.setStyleSheet(secondary)
        self.orders_title.setStyleSheet(f"color: {t['text']}; font-size: {t['font_body']}pt; font-weight: {t['weight_semibold']}; "
                                        "background: transparent;")
        for label in (self.rank_message, self.chart_message, self.orders_message):
            label.setStyleSheet(f"color: {t['overdue']}; font-size: {t['font_body']}pt; background: transparent;")
