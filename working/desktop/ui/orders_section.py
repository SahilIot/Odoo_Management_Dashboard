"""All purchase orders section of Purchase Analytics (Stage 7B.4): a searchable, filterable, sortable, paged list of every cached order
with a detail panel for the selected order.

Read-only: one options call, the listing (``GET /purchases`` with server-side search, filters, sorting and paging) and the single-order
read for the detail panel. The days since the expected date are calculated here from the order's own expected date and the business date
(Asia/Kolkata), only for confirmed open orders whose expected date is before today. They are not a finding that the order is late or
unreceived: receipts are not read, so the receipt status is never guessed. A missing value is a dash, never a zero. Amounts are shown
per order in the order's own currency and are never added up or converted.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Callable, Mapping

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDateEdit, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.api.purchase_models import LINK_UNAVAILABLE_TEXT, validate_record_link
from desktop.ui.attention_section import DASH, RECEIPT_NOTE, as_of_text, ist_date
from desktop.ui.purchase_detail import link_item, order_age_days, order_id_at, schedule_short, show_purchase_detail
from desktop.ui.purchase_page import default_opener
from desktop.ui.supplier_section import amount_text
from desktop.ui.widgets import EmptyState, LoadingState, Panel, StateBanner, Themed
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]

PAGE_SIZE = 25
ANY_DATE = QDate(2000, 1, 1)
UNASSIGNED = "__unassigned__"
IST = timezone(timedelta(hours=5, minutes=30))
NOT_CONNECTED_TEXT = "This section is not connected to the service."
AMOUNT_NOTE = "Amounts are shown in each order's own currency. They are never added together or converted."
STATUS_CHOICES = (("All statuses", None), ("Open orders", "open"), ("Closed orders", "closed"), ("RFQ and RFQ Sent", "draft"),
                  ("To Approve", "pending_approval"), ("Confirmed", "confirmed"), ("Cancelled", "cancelled"))
SORT_CHOICES = (("Order date", "order_date"), ("Expected date", "expected_date"), ("Order number", "number"), ("Supplier", "supplier"),
                ("Buyer", "buyer"), ("Status", "status"), ("Last updated", "last_updated"))
DIRECTION_CHOICES = (("Newest / highest first", "desc"), ("Oldest / lowest first", "asc"))
AGE_CHOICES = (("Any order age", None), ("Ordered within 3 days", "within_3"), ("Ordered more than 3 days ago", "over_3"),
               ("Ordered more than 7 days ago", "over_7"), ("Ordered more than 15 days ago", "over_15"))
SCHEDULE_CHOICES = (("Any schedule", None), ("On time: today or later", "on_time"), ("Approaching: next 3 days", "approaching"),
                    ("Scheduled date passed", "passed"), ("No scheduled date", "none"))
SCHEDULE_NOTE = ("Schedule filters and status apply to confirmed open orders only. A passed date is not a finding that an order is late "
                 "or unreceived: receipt data is not available. Order age is counted from the order date, separately from any delivery date.")
DELAY_NOTE = SCHEDULE_NOTE + " " + RECEIPT_NOTE
HEADERS = ("Order", "Supplier", "Buyer", "Status", "Order date (IST)", "Order age (days)", "Expected date (IST)", "Schedule", "Amount",
           "Last updated (IST)")
HEADER_SORT = {0: "number", 1: "supplier", 2: "buyer", 3: "status", 4: "order_date", 6: "expected_date", 9: "last_updated"}
SORT_HEADER = {v: k for k, v in HEADER_SORT.items()}
DETAIL_HINT = "Select an order to see its details."


def business_today() -> date:
    return datetime.now(IST).date()


def days_since_expected(row, today: date) -> int | None:
    """Whole days since the expected date for a confirmed open order whose expected date is before today; otherwise None."""
    if not (row.group == "confirmed" and row.is_open):
        return None
    text = ist_date(row.expected_arrival)
    if text == DASH:
        return None
    try:
        days = (today - date.fromisoformat(text)).days
    except ValueError:
        return None
    return days if days >= 1 else None


def delay_text(row, today: date) -> str:
    days = days_since_expected(row, today)
    return DASH if days is None else f"{days:,}"


class OrdersSection(QWidget, Themed):
    session_expired = Signal()

    def __init__(self, tokens: Tokens, api: ApiClient | None = None, runner: TaskRunner | None = None, parent: QWidget | None = None,
                 *, today_fn: Callable[[], date] = business_today, opener: Callable[[str], bool] = default_opener,
                 preset: Mapping[str, object] | None = None, title: str = "Purchase orders", accessible: str = "All purchase orders",
                 intro: str | None = None):
        super().__init__(parent)
        self.preset = dict(preset or {})
        self._title, self._intro = title, intro
        self._init_theme(tokens)
        self._api, self._runner = api, runner
        self._today_fn, self._opener = today_fn, opener
        self.setObjectName("orders_section")
        self.setAccessibleName(accessible)
        self.loaded = False
        self.loading = False
        self.requests_started = 0
        self.page = 1
        self.pages = 1
        self.total = 0
        self.link_base: str | None = None
        self.rows: tuple = ()
        self.selected_id: int | None = None
        self.detail = None
        self._list_generation = 0
        self._options_generation = 0
        self._detail_generation = 0
        self._meta_truncated = False
        self._has_list = False
        self._pending = 0

        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(16)

        top = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setObjectName("orders_status")
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setWordWrap(True)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setAccessibleName("Refresh purchase orders")
        self.refresh_button.clicked.connect(self.reload)
        top.addWidget(self.status_label, 1)
        top.addWidget(self.refresh_button, 0, Qt.AlignTop)
        col.addLayout(top)

        self.banners = QVBoxLayout()
        self.banners.setSpacing(8)
        col.addLayout(self.banners)
        self.notes = [StateBanner("info", DELAY_NOTE, tokens), StateBanner("info", AMOUNT_NOTE, tokens)]
        for n in self.notes:
            col.addWidget(n)

        # ---- filters ----
        self.filter_panel = Panel("Search and filter", tokens, None)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("orders_search")
        self.search_edit.setMaxLength(64)
        self.search_edit.setPlaceholderText("Order number")
        self.search_edit.setAccessibleName("Search purchase orders")
        self.status_combo = self._combo("orders_status_filter", "Filter by status", STATUS_CHOICES)
        self.supplier_combo = self._combo("orders_supplier_filter", "Filter by supplier", (("All suppliers", None),))
        self.buyer_combo = self._combo("orders_buyer_filter", "Filter by buyer", (("All buyers", None), ("No buyer assigned", UNASSIGNED)))
        self.age_combo = self._combo("orders_age_filter", "Filter by order age", AGE_CHOICES)
        self.schedule_combo = self._combo("orders_schedule_filter", "Filter by schedule", SCHEDULE_CHOICES)
        self.date_field_combo = self._combo("orders_date_field", "Date to filter", (("Order date", "order"), ("Expected date", "expected")))
        self.date_from = self._date_edit("orders_date_from", "Date from")
        self.date_to = self._date_edit("orders_date_to", "Date to")
        self.sort_combo = self._combo("orders_sort", "Sort by", SORT_CHOICES)
        self.direction_combo = self._combo("orders_direction", "Sort direction", DIRECTION_CHOICES)
        for r, items in enumerate((
                (("Search", self.search_edit), ("Status", self.status_combo)),
                (("Supplier", self.supplier_combo), ("Buyer", self.buyer_combo)),
                (("Order age", self.age_combo), ("Schedule", self.schedule_combo)),
                (("Date", self.date_field_combo), ("From", self.date_from), ("To", self.date_to)),
                (("Sort by", self.sort_combo), ("Direction", self.direction_combo)))):
            c = 0
            for caption, widget in items:
                label = QLabel(caption + ":")
                label.setTextFormat(Qt.PlainText)
                grid.addWidget(label, r, c)
                grid.addWidget(widget, r, c + 1)
                c += 2
        self.filter_panel.body.addLayout(grid)
        buttons = QHBoxLayout()
        self.apply_button = QPushButton("Apply")
        self.clear_button = QPushButton("Clear filters")
        self.filter_message = QLabel("")
        self.filter_message.setObjectName("orders_filter_message")
        self.filter_message.setTextFormat(Qt.PlainText)
        self.filter_message.setWordWrap(True)
        self.filter_message.hide()
        buttons.addWidget(self.apply_button)
        buttons.addWidget(self.clear_button)
        buttons.addWidget(self.filter_message, 1)
        self.filter_panel.body.addLayout(buttons)
        self.apply_button.clicked.connect(self.apply_filters)
        self.clear_button.clicked.connect(self.clear_filters)
        self.search_edit.returnPressed.connect(self.apply_filters)
        col.addWidget(self.filter_panel)

        # ---- list ----
        self.list_panel = Panel(title, tokens, intro or "Search, filters, sorting and paging are done by the service on the cached data. "
                                               "Click a column heading to sort by it, or an order number to open its details.")
        paging = QHBoxLayout()
        self.page_label = QLabel(DASH)
        self.page_label.setTextFormat(Qt.PlainText)
        self.prev_button = QPushButton("Previous")
        self.next_button = QPushButton("Next")
        self.prev_button.clicked.connect(lambda: self._go(self.page - 1))
        self.next_button.clicked.connect(lambda: self._go(self.page + 1))
        paging.addWidget(self.page_label, 1)
        paging.addWidget(self.prev_button)
        paging.addWidget(self.next_button)
        self.list_panel.body.addLayout(paging)
        self.loading_state = LoadingState("Loading purchase orders…", tokens)
        self.loading_state.hide()
        self.list_panel.body.addWidget(self.loading_state)
        self.list_message = QLabel("")
        self.list_message.setObjectName("orders_list_message")
        self.list_message.setTextFormat(Qt.PlainText)
        self.list_message.setWordWrap(True)
        self.list_message.hide()
        self.list_panel.body.addWidget(self.list_message)
        self.table = QTableWidget(0, len(HEADERS))
        self.table.setObjectName("orders_table")
        self.table.setAccessibleName("Purchase orders")
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setMinimumHeight(260)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(True)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setSortIndicator(SORT_HEADER["order_date"], Qt.DescendingOrder)
        for i in range(len(HEADERS) - 1):
            header.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        header.sectionClicked.connect(self._header_clicked)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.cellClicked.connect(self._po_clicked)
        self.list_panel.body.addWidget(self.table)
        self.empty_state = EmptyState("No purchase orders", "", tokens)
        self.empty_state.hide()
        self.list_panel.body.addWidget(self.empty_state)
        col.addWidget(self.list_panel)

        # ---- detail ----
        self.detail_panel = Panel("Order details", tokens, None)
        self.detail_title = QLabel(DETAIL_HINT)
        self.detail_title.setObjectName("orders_detail_title")
        self.detail_title.setTextFormat(Qt.PlainText)
        self.detail_title.setWordWrap(True)
        self.detail_panel.body.addWidget(self.detail_title)
        self.detail_loading = LoadingState("Loading order…", tokens)
        self.detail_loading.hide()
        self.detail_panel.body.addWidget(self.detail_loading)
        self.detail_message = QLabel("")
        self.detail_message.setObjectName("orders_detail_message")
        self.detail_message.setTextFormat(Qt.PlainText)
        self.detail_message.setWordWrap(True)
        self.detail_message.hide()
        self.detail_panel.body.addWidget(self.detail_message)
        self.detail_grid = QGridLayout()
        self.detail_grid.setHorizontalSpacing(16)
        self.detail_grid.setVerticalSpacing(6)
        self.detail_panel.body.addLayout(self.detail_grid)
        self.detail_values: dict[str, QLabel] = {}
        self.open_button = QPushButton("Open in the source system")
        self.open_button.setObjectName("orders_open_button")
        self.open_button.clicked.connect(self.open_selected)
        self.open_button.hide()
        self.detail_panel.body.addWidget(self.open_button, 0, Qt.AlignLeft)
        col.addWidget(self.detail_panel)

        self._apply_preset()
        self._set_paging()
        self._restyle()
        if api is None or runner is None:
            self.status_label.setText(NOT_CONNECTED_TEXT)
            self.refresh_button.setEnabled(False)
            self.apply_button.setEnabled(False)

    # ---- construction helpers -----------------------------------------------------------------------------------------------
    @staticmethod
    def _combo(name: str, accessible: str, choices) -> QComboBox:
        box = QComboBox()
        box.setObjectName(name)
        box.setAccessibleName(accessible)
        box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        box.setMinimumContentsLength(14)
        for label, data in choices:
            box.addItem(label, data)
        return box

    @staticmethod
    def _date_edit(name: str, accessible: str) -> QDateEdit:
        edit = QDateEdit()
        edit.setObjectName(name)
        edit.setAccessibleName(accessible)
        edit.setCalendarPopup(True)
        edit.setDisplayFormat("yyyy-MM-dd")
        edit.setMinimumDate(ANY_DATE)
        edit.setSpecialValueText("Any date")
        edit.setDate(ANY_DATE)
        return edit

    # ---- page interface -----------------------------------------------------------------------------------------------------
    @property
    def connected(self) -> bool:
        return self._api is not None and self._runner is not None

    def ensure_loaded(self) -> None:
        if self.connected and not self.loaded and not self.loading and self.requests_started == 0:
            self.reload()

    def invalidate(self) -> None:
        self._list_generation += 1
        self._options_generation += 1
        self._detail_generation += 1
        self.loading = False
        self._pending = 0
        self.loading_state.stop()
        self.loading_state.hide()
        self.detail_loading.stop()
        self.detail_loading.hide()
        if self.connected:
            self.refresh_button.setEnabled(True)

    # ---- filters ---------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _date_text(edit: QDateEdit) -> str | None:
        return None if edit.date() <= ANY_DATE else edit.date().toString("yyyy-MM-dd")

    def current_filters(self) -> dict:
        buyer = self.buyer_combo.currentData()
        return {"search": self.search_edit.text().strip() or None, "group": self.status_combo.currentData(),
                "supplier_id": self.supplier_combo.currentData(), "user_id": buyer if isinstance(buyer, int) else None,
                "unassigned": buyer == UNASSIGNED, "date_field": self.date_field_combo.currentData(),
                "date_from": self._date_text(self.date_from), "date_to": self._date_text(self.date_to),
                "age": self.age_combo.currentData(), "schedule": self.schedule_combo.currentData(),
                "sort": self.sort_combo.currentData(), "direction": self.direction_combo.currentData()}

    def apply_filters(self) -> None:
        f = self.current_filters()
        if f["date_from"] and f["date_to"] and f["date_from"] > f["date_to"]:
            self.filter_message.setText("The 'From' date is after the 'To' date. Nothing was changed.")
            self.filter_message.show()
            return
        self.filter_message.hide()
        self.page = 1
        self._sync_indicator()
        self._load_list()

    def clear_filters(self) -> None:
        """Back to the section's own starting point (no filters, or the preset the section was made with)."""
        self.search_edit.clear()
        for combo in (self.status_combo, self.supplier_combo, self.buyer_combo, self.date_field_combo, self.age_combo, self.schedule_combo):
            combo.setCurrentIndex(0)
        self.date_from.setDate(ANY_DATE)
        self.date_to.setDate(ANY_DATE)
        self.sort_combo.setCurrentIndex(0)
        self.direction_combo.setCurrentIndex(0)
        self._apply_preset()
        self.apply_filters()

    def _apply_preset(self) -> None:
        for key, combo in (("group", self.status_combo), ("age", self.age_combo), ("schedule", self.schedule_combo),
                           ("sort", self.sort_combo), ("direction", self.direction_combo)):
            if key in self.preset:
                combo.setCurrentIndex(max(0, combo.findData(self.preset[key])))
        self._sync_indicator()

    def _sync_indicator(self) -> None:
        field = self.sort_combo.currentData()
        header = self.table.horizontalHeader()
        header.setSortIndicator(SORT_HEADER[field], Qt.DescendingOrder if self.direction_combo.currentData() == "desc" else Qt.AscendingOrder)

    def _header_clicked(self, index: int) -> None:
        field = HEADER_SORT.get(index)
        if field is None:
            return
        if self.sort_combo.currentData() == field:
            self.direction_combo.setCurrentIndex(1 - self.direction_combo.currentIndex())
        else:
            self.sort_combo.setCurrentIndex(self.sort_combo.findData(field))
            self.direction_combo.setCurrentIndex(1 if field in ("number", "supplier", "buyer", "status") else 0)
        self.apply_filters()

    # ---- loading ------------------------------------------------------------------------------------------------------------
    def reload(self) -> None:
        if not self.connected:
            return
        self._options_generation += 1
        generation = self._options_generation
        self._pending = 2
        self.loading = True
        self.requests_started += 1
        self.refresh_button.setEnabled(False)
        self.status_label.setText("Loading…")
        self._runner.submit(self._api.get_purchase_options, lambda data: self._options_ok(generation, data),
                            lambda exc: self._options_failed(generation, exc))
        self._request_list()

    def _load_list(self) -> None:
        if self.connected:
            self._request_list()

    def _request_list(self) -> None:
        self._list_generation += 1
        generation = self._list_generation
        f, page = self.current_filters(), self.page
        self.loading_state.show()
        self.loading_state.start()
        self._set_paging(busy=True)
        self._runner.submit(lambda: self._api.list_purchases(page=page, page_size=PAGE_SIZE, **f),
                            lambda data: self._list_ok(generation, data), lambda exc: self._list_failed(generation, exc))

    def _settle(self) -> None:
        self._pending = max(0, self._pending - 1)
        if self._pending == 0:
            self.loading = False
            self.loaded = True
            self.refresh_button.setEnabled(True)

    def _options_ok(self, generation: int, options) -> None:
        if generation != self._options_generation:
            return
        keep_s, keep_b = self.supplier_combo.currentData(), self.buyer_combo.currentData()
        for combo, first, items, keep in ((self.supplier_combo, (("All suppliers", None),), options.suppliers, keep_s),
                                          (self.buyer_combo, (("All buyers", None), ("No buyer assigned", UNASSIGNED)), options.users, keep_b)):
            combo.blockSignals(True)
            combo.clear()
            for label, data in first:
                combo.addItem(label, data)
            for item_id, name in items:
                combo.addItem(name, item_id)
            index = combo.findData(keep) if keep is not None else 0
            combo.setCurrentIndex(max(index, 0))
            combo.blockSignals(False)
        self._settle()

    def _options_failed(self, generation: int, exc: BaseException) -> None:
        if generation != self._options_generation:
            return
        self._settle()
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
        # without the option lists the supplier and buyer filters simply stay at "All"; the list itself is unaffected

    # ---- the list -----------------------------------------------------------------------------------------------------------
    def _list_ok(self, generation: int, data) -> None:
        if generation != self._list_generation:
            return
        self.loading_state.stop()
        self.loading_state.hide()
        self.link_base = data.link.base
        self.rows = data.items
        self._has_list = True
        self.total, self.pages = data.total, max(1, data.pages)
        self.page = min(max(1, data.page), self.pages)
        self._clear_banners()
        if data.truncated:
            self.banners.addWidget(StateBanner("partial", f"The cache holds only the first {data.record_limit:,} orders, so some orders "
                                               "are not included.", self.tokens))
        self.list_message.hide()
        self._fill_table()
        if not data.items:
            self.empty_state.title_label.setText("No purchase orders to show")
            self.empty_state.text_label.setText("No cached purchase order matches the search and filters." if self._filtered()
                                                else "No purchase orders are in the cached data.")
            self.empty_state.show()
            self.table.hide()
        else:
            self.empty_state.hide()
            self.table.show()
        self._set_paging()
        self._settle()
        self.status_label.setText(f"{self.total:,} purchase order(s) match." if self._filtered() else f"{self.total:,} purchase order(s) in the cache.")

    def _filtered(self) -> bool:
        f = self.current_filters()
        return any(f[k] for k in ("search", "group", "supplier_id", "user_id", "unassigned", "date_from", "date_to", "age", "schedule"))

    def _list_failed(self, generation: int, exc: BaseException) -> None:
        if generation != self._list_generation:
            return
        self.loading_state.stop()
        self.loading_state.hide()
        self._settle()
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
            return
        self.rows = ()
        self._has_list = False
        self.total = 0
        self.table.setRowCount(0)
        self.table.hide()
        self.empty_state.hide()
        self.list_message.setText("Error: " + self._error_text(exc) + " Use Refresh to try again.")
        self.list_message.show()
        self.status_label.setText("Error: " + self._error_text(exc))
        self._set_paging()

    def _fill_table(self) -> None:
        today = self._today_fn()
        t = self.table
        t.blockSignals(True)
        t.setRowCount(len(self.rows))
        keep = None
        for r, o in enumerate(self.rows):
            age = order_age_days(o, today)
            cells = [o.number or "No number", o.supplier or "No supplier", o.responsible or "Not assigned", o.state_label,
                     ist_date(o.order_date), DASH if age is None else f"{age:,}", ist_date(o.expected_arrival), schedule_short(o, today),
                     amount_text(o), ist_date(o.last_updated)]
            for ci, text in enumerate(cells):
                if ci == 0:
                    t.setItem(r, 0, link_item(text, o.id, self.tokens))
                    continue
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                if ci in (5, 8):
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                t.setItem(r, ci, item)
            if o.id == self.selected_id:
                keep = r
        t.resizeRowsToContents()
        if keep is not None:
            t.selectRow(keep)
        t.blockSignals(False)

    def _po_clicked(self, row: int, column: int) -> None:
        """A click on the order number opens the order's detail window."""
        if column != 0:
            return
        order_id = order_id_at(self.table, row)
        if order_id is not None:
            show_purchase_detail(self, order_id, today_fn=self._today_fn, opener=self._opener)

    # ---- paging ---------------------------------------------------------------------------------------------------------------
    def _go(self, page: int) -> None:
        if 1 <= page <= self.pages and page != self.page and self.connected:
            self.page = page
            self._request_list()

    def _set_paging(self, busy: bool = False) -> None:
        self.page_label.setText(f"Page {self.page:,} of {self.pages:,}  |  {self.total:,} order(s)" if self._has_list else DASH)
        self.prev_button.setEnabled(not busy and self.page > 1)
        self.next_button.setEnabled(not busy and self.page < self.pages)

    # ---- the detail panel ---------------------------------------------------------------------------------------------------
    def _selection_changed(self) -> None:
        sel = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if sel and 0 <= sel[0].row() < len(self.rows):
            self.select_order(self.rows[sel[0].row()].id)

    def select_order(self, order_id: int) -> None:
        self.selected_id = order_id
        if not self.connected:
            return
        self._detail_generation += 1
        generation, link_base = self._detail_generation, self.link_base
        self.detail_message.hide()
        self.detail_loading.show()
        self.detail_loading.start()
        self._runner.submit(lambda: self._api.get_purchase(order_id, link_base=link_base), lambda row: self._detail_ok(generation, row),
                            lambda exc: self._detail_failed(generation, exc))

    def _detail_ok(self, generation: int, row) -> None:
        if generation != self._detail_generation:
            return
        self.detail_loading.stop()
        self.detail_loading.hide()
        self.detail = row
        self.detail_message.hide()
        today = self._today_fn()
        days = days_since_expected(row, today)
        self.detail_title.setText(f"Order {row.number or 'without a number'}")
        facts = (("Supplier", row.supplier or "No supplier"), ("Responsible buyer", row.responsible or "Not assigned"),
                 ("Status", row.state_label), ("Order date (IST)", ist_date(row.order_date)),
                 ("Expected date (IST)", ist_date(row.expected_arrival)),
                 ("Days since expected date", DASH if days is None else f"{days:,} (calculated; receipt status is not known)"),
                 ("Amount", amount_text(row)), ("Last updated (IST)", ist_date(row.last_updated)),
                 ("Open order", "Yes" if row.is_open else "No"), ("Record number", str(row.id)))
        while self.detail_grid.count():
            item = self.detail_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.detail_values = {}
        for i, (caption, value) in enumerate(facts):
            cap = QLabel(caption + ":")
            val = QLabel(value)
            val.setObjectName("detail_" + caption.split(" (")[0].lower().replace(" ", "_"))
            for lab in (cap, val):
                lab.setTextFormat(Qt.PlainText)
                lab.setWordWrap(True)
            self.detail_grid.addWidget(cap, i, 0, Qt.AlignTop)
            self.detail_grid.addWidget(val, i, 1)
            self.detail_values[caption] = val
        self._restyle()
        self.open_button.setVisible(True)
        self.open_button.setEnabled(row.link is not None)
        self.open_button.setToolTip("" if row.link is not None else LINK_UNAVAILABLE_TEXT)

    def _detail_failed(self, generation: int, exc: BaseException) -> None:
        if generation != self._detail_generation:
            return
        self.detail_loading.stop()
        self.detail_loading.hide()
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
            return
        self.detail = None
        self.open_button.hide()
        self.detail_message.setText("Error: " + self._error_text(exc) + " Select the order again to retry.")
        self.detail_message.show()

    def open_selected(self) -> bool:
        row = self.detail
        if row is None or row.link is None:
            return False
        checked = validate_record_link(row.link, row.id, self.link_base)
        if checked is None:
            self.detail_message.setText("The link was not opened: " + LINK_UNAVAILABLE_TEXT)
            self.detail_message.show()
            return False
        return bool(self._opener(checked))

    # ---- banners ------------------------------------------------------------------------------------------------------------------
    def _clear_banners(self) -> None:
        while self.banners.count():
            item = self.banners.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    @staticmethod
    def _error_text(exc: BaseException) -> str:
        return exc.message if isinstance(exc, ApiError) else "Something went wrong."

    # ---- theme -------------------------------------------------------------------------------------------------------------------
    def _restyle(self) -> None:
        t = self.tokens
        body = f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;"
        for label in (self.status_label, self.page_label, self.detail_title):
            label.setStyleSheet(body)
        for label in (self.list_message, self.detail_message, self.filter_message):
            label.setStyleSheet(f"color: {t['overdue']}; font-size: {t['font_body']}pt; background: transparent;")
