"""Purchase dashboard page: summary cards, filters, a paginated Purchase Order table and "Open in Odoo" links.

All data comes from the backend API (never from Odoo directly). The page holds no credentials. Every record link is
validated by ``desktop.api.purchase_models.validate_record_link`` when the response is parsed and once more just before
it is opened. Links open in the user's default browser only; if no link is available the button is disabled with an
explanation, and there is never a fallback to the Odoo start page.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Callable

from PySide6.QtCore import QDate, QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDateEdit, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
                               QLineEdit, QProgressBar, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.api.purchase_models import LINK_UNAVAILABLE_TEXT, PurchaseListing, PurchaseOptions, PurchaseSummary, validate_record_link
from desktop.ui.pages import plain_label
from desktop.workers import TaskRunner

LINK_LABEL = "Open in Odoo ↗"
HEADERS = ("Purchase Order", "Supplier", "Order date", "Expected arrival", "Responsible user", "Status", "Total amount",
           "Currency", "Last updated", "Open in Odoo")
LINK_COLUMN = len(HEADERS) - 1
CARDS = (("total", "Total Purchase Orders"), ("draft", "Draft"), ("pending_approval", "Pending approval"),
         ("confirmed", "Confirmed"), ("cancelled", "Cancelled"), ("open", "Open orders"), ("unassigned", "Unassigned orders"))
GROUP_CHOICES = (("All statuses", None), ("Draft", "draft"), ("Pending approval", "pending_approval"), ("Confirmed", "confirmed"),
                 ("Cancelled", "cancelled"), ("Open", "open"), ("Closed", "closed"))
UNASSIGNED = "unassigned"
PAGE_SIZE = 25
EMPTY_NO_DATA = "No purchase orders have been synchronised yet."
EMPTY_FILTERED = "No purchase orders match the current filters."
NO_LINK_BASE_TEXT = "The Odoo web address is not configured on the backend, so links are disabled."
ANY_DATE = QDate(2000, 1, 1)


def format_amount(value: str | None) -> str:
    if value is None:
        return "-"
    try:
        amount = Decimal(value)
    except InvalidOperation:
        return "-"
    return f"{amount:,.2f}" if amount.is_finite() else "-"


def format_when(value: str | None, *, with_time: bool = True) -> str:
    if not value:
        return "-"
    try:
        local = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return "-"
    return local.strftime("%Y-%m-%d %H:%M" if with_time else "%Y-%m-%d")


def default_opener(url: str) -> bool:
    return QDesktopServices.openUrl(QUrl(url))


class PurchaseDashboardPage(QWidget):
    session_expired = Signal()

    def __init__(self, api: ApiClient, runner: TaskRunner, *, opener: Callable[[str], bool] = default_opener,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._api, self._runner, self._opener = api, runner, opener
        self._generation = 0
        self._link_base: str | None = None
        self._link_message: str | None = None
        self.loaded = False
        self.page_number = 1
        self.pages = 1
        self.last_listing: PurchaseListing | None = None

        self.title_label = plain_label("Purchase", object_name="page_title", bold=True)
        self.status = plain_label("", object_name="status")
        self.freshness = plain_label("", object_name="freshness")
        self.progress = QProgressBar()
        self.progress.setObjectName("progress")
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.hide()

        # summary cards
        self.card_values: dict[str, object] = {}
        cards = QGridLayout()
        for column, (key, title) in enumerate(CARDS):
            frame = QFrame()
            frame.setFrameShape(QFrame.StyledPanel)
            inner = QVBoxLayout(frame)
            value = plain_label("-", object_name=f"card_{key}_value", bold=True)
            inner.addWidget(plain_label(title, object_name=f"card_{key}_title"))
            inner.addWidget(value)
            cards.addWidget(frame, 0, column)
            self.card_values[key] = value
        self.confirmed_value = plain_label("", object_name="confirmed_value")

        # filters
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("search_edit")
        self.search_edit.setPlaceholderText("Search Purchase Order number")
        self.search_edit.setMaxLength(64)
        self.status_combo = QComboBox()
        self.status_combo.setObjectName("status_combo")
        for label, data in GROUP_CHOICES:
            self.status_combo.addItem(label, data)
        self.supplier_combo = QComboBox()
        self.supplier_combo.setObjectName("supplier_combo")
        self.user_combo = QComboBox()
        self.user_combo.setObjectName("user_combo")
        self.date_field_combo = QComboBox()
        self.date_field_combo.setObjectName("date_field_combo")
        self.date_field_combo.addItem("Order date", "order")
        self.date_field_combo.addItem("Expected arrival", "expected")
        self.date_from = self._date_edit("date_from")
        self.date_to = self._date_edit("date_to")
        self.apply_button = QPushButton("Apply filters")
        self.apply_button.setObjectName("apply_button")
        self.clear_button = QPushButton("Clear")
        self.clear_button.setObjectName("clear_button")
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setObjectName("refresh_button")
        self._reset_option_combos(PurchaseOptions((), ()))
        filters = QHBoxLayout()
        for widget in (self.search_edit, self.status_combo, self.supplier_combo, self.user_combo, self.date_field_combo,
                       self.date_from, self.date_to, self.apply_button, self.clear_button, self.refresh_button):
            filters.addWidget(widget)

        # table and pagination
        self.table = QTableWidget(0, len(HEADERS))
        self.table.setObjectName("table")
        self.table.setHorizontalHeaderLabels(list(HEADERS))
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.prev_button = QPushButton("Previous")
        self.prev_button.setObjectName("prev_button")
        self.next_button = QPushButton("Next")
        self.next_button.setObjectName("next_button")
        self.page_label = plain_label("", object_name="page_label")
        pager = QHBoxLayout()
        pager.addWidget(self.prev_button)
        pager.addWidget(self.next_button)
        pager.addWidget(self.page_label, 1)

        layout = QVBoxLayout(self)
        for item in (self.title_label, self.freshness):
            layout.addWidget(item)
        layout.addLayout(cards)
        layout.addWidget(self.confirmed_value)
        layout.addLayout(filters)
        layout.addWidget(self.progress)
        layout.addWidget(self.status)
        layout.addWidget(self.table, 1)
        layout.addLayout(pager)

        self.apply_button.clicked.connect(self._apply)
        self.search_edit.returnPressed.connect(self._apply)
        self.clear_button.clicked.connect(self._clear)
        self.refresh_button.clicked.connect(self.reload_all)
        self.prev_button.clicked.connect(self._previous)
        self.next_button.clicked.connect(self._next)
        self._set_paging(False)

    # ---- construction helpers ---------------------------------------------------------------------------------------
    @staticmethod
    def _date_edit(name: str) -> QDateEdit:
        edit = QDateEdit()
        edit.setObjectName(name)
        edit.setCalendarPopup(True)
        edit.setDisplayFormat("yyyy-MM-dd")
        edit.setMinimumDate(ANY_DATE)
        edit.setSpecialValueText("Any date")
        edit.setDate(ANY_DATE)
        return edit

    def _reset_option_combos(self, options: PurchaseOptions) -> None:
        keep_supplier, keep_user = self.supplier_combo.currentData(), self.user_combo.currentData()
        self.supplier_combo.clear()
        self.supplier_combo.addItem("All suppliers", None)
        for supplier_id, name in options.suppliers:
            self.supplier_combo.addItem(name, supplier_id)
        self.user_combo.clear()
        self.user_combo.addItem("All responsible users", None)
        self.user_combo.addItem("Unassigned", UNASSIGNED)
        for user_id, name in options.users:
            self.user_combo.addItem(name, user_id)
        for combo, keep in ((self.supplier_combo, keep_supplier), (self.user_combo, keep_user)):
            index = combo.findData(keep) if keep is not None else 0
            combo.setCurrentIndex(max(index, 0))

    # ---- loading ------------------------------------------------------------------------------------------------------
    def ensure_loaded(self) -> None:
        if not self.loaded:
            self.reload_all()

    def invalidate(self) -> None:
        self._generation += 1

    def current_filters(self) -> dict:
        user = self.user_combo.currentData()
        return {"search": self.search_edit.text().strip() or None, "group": self.status_combo.currentData(),
                "supplier_id": self.supplier_combo.currentData(), "user_id": user if isinstance(user, int) else None,
                "unassigned": user == UNASSIGNED, "date_field": self.date_field_combo.currentData(),
                "date_from": self._date_text(self.date_from), "date_to": self._date_text(self.date_to)}

    @staticmethod
    def _date_text(edit: QDateEdit) -> str | None:
        return None if edit.date() <= ANY_DATE else edit.date().toString("yyyy-MM-dd")

    def _busy(self, busy: bool) -> None:
        self.progress.setVisible(busy)
        self.refresh_button.setEnabled(not busy)
        self.apply_button.setEnabled(not busy)
        if busy:
            self._set_paging(False)

    def _set_paging(self, enabled: bool) -> None:
        self.prev_button.setEnabled(enabled and self.page_number > 1)
        self.next_button.setEnabled(enabled and self.page_number < self.pages)

    def reload_all(self) -> None:
        """Summary, filter options and the current page (three read-only API calls on a worker thread)."""
        self._start(lambda: (self._api.get_purchase_summary(), self._api.get_purchase_options(), self._fetch_list()),
                    self._on_all_loaded)

    def reload_list(self) -> None:
        self._start(self._fetch_list, self._on_list_loaded)

    def _fetch_list(self) -> PurchaseListing:
        return self._api.list_purchases(page=self.page_number, page_size=PAGE_SIZE, **self.current_filters())

    def _start(self, fetch, on_success) -> None:
        self._generation += 1
        generation = self._generation
        self._busy(True)
        self.status.setText("Loading purchase orders...")
        self._runner.submit(fetch, lambda data: self._guard(generation, on_success, data), lambda exc: self._on_failed(generation, exc))

    def _guard(self, generation: int, handler, data) -> None:
        if generation == self._generation:
            handler(data)

    def _on_all_loaded(self, data) -> None:
        summary, options, listing = data
        self._show_summary(summary)
        self._reset_option_combos(options)
        self._on_list_loaded(listing)

    def _on_list_loaded(self, listing: PurchaseListing) -> None:
        self._busy(False)
        self.loaded = True
        self.last_listing = listing
        self.pages = max(listing.pages, 1)
        self._link_base = listing.link.base
        self._link_message = listing.link.message
        self._fill_table(listing)
        self._set_paging(True)
        self.page_label.setText(f"Page {listing.page} of {self.pages}  |  {listing.total} order(s)")
        if listing.total == 0:
            filtered = any(v not in (None, False, "order") for v in self.current_filters().values())
            self.status.setText(EMPTY_FILTERED if filtered else EMPTY_NO_DATA)
        else:
            self.status.setText("" if listing.link.configured else NO_LINK_BASE_TEXT)

    def _on_failed(self, generation: int, exc: BaseException) -> None:
        if generation != self._generation:
            return
        self._busy(False)
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
            return
        self.table.setRowCount(0)
        self.page_label.setText("")
        self._set_paging(False)
        self.status.setText("Error: " + (exc.message if isinstance(exc, ApiError) else "Something went wrong. Please try again."))

    # ---- rendering ----------------------------------------------------------------------------------------------------
    def _show_summary(self, summary: PurchaseSummary) -> None:
        for key, label in self.card_values.items():
            label.setText(f"{getattr(summary, key):,}")
        if summary.confirmed_value:
            parts = [f"{format_amount(v.confirmed_total)} {v.currency} ({v.confirmed_orders})" for v in summary.confirmed_value]
            self.confirmed_value.setText("Confirmed value by currency (never converted): " + "; ".join(parts))
        else:
            self.confirmed_value.setText("Confirmed value by currency (never converted): none")
        self.freshness.setText("Data synchronised: " + format_when(summary.data_as_of) if summary.data_as_of
                               else "No purchase data has been synchronised yet.")
        if summary.other:
            self.freshness.setText(self.freshness.text() + f"  |  {summary.other} order(s) with an unrecognised status")

    def _fill_table(self, listing: PurchaseListing) -> None:
        self.table.setRowCount(len(listing.items))
        for r, row in enumerate(listing.items):
            cells = (row.number or "-", row.supplier or "-", format_when(row.order_date), format_when(row.expected_arrival),
                     "Unassigned" if row.unassigned else (row.responsible or "-"), row.state_label,
                     format_amount(row.amount_total), row.currency or "-", format_when(row.last_updated))
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if c == 6:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if c == 4 and row.unassigned:
                    font = item.font()
                    font.setItalic(True)
                    font.setBold(True)
                    item.setFont(font)
                    item.setToolTip("No responsible user is assigned to this order.")
                self.table.setItem(r, c, item)
            self.table.setCellWidget(r, LINK_COLUMN, self._link_button(row.id, row.link))

    def _link_button(self, record_id: int, link: str | None) -> QPushButton:
        button = QPushButton(LINK_LABEL)
        button.setObjectName(f"link_button_{record_id}")
        button.setFlat(True)
        if link is None:
            button.setEnabled(False)
            button.setToolTip(self._link_message or (NO_LINK_BASE_TEXT if self._link_base is None else LINK_UNAVAILABLE_TEXT))
        else:
            button.setToolTip("Opens this Purchase Order in your default browser.")
            button.clicked.connect(lambda _=False, rid=record_id, url=link: self.open_link(rid, url))
        return button

    def open_link(self, record_id: int, url: str) -> bool:
        """Re-validates against the backend-reported web address, then opens in the default browser. Never a fallback."""
        checked = validate_record_link(url, record_id, self._link_base)
        if checked is None:
            self.status.setText("The link was not opened: " + LINK_UNAVAILABLE_TEXT)
            return False
        return bool(self._opener(checked))

    # ---- actions ------------------------------------------------------------------------------------------------------
    def _apply(self) -> None:
        if self.date_from.date() > ANY_DATE and self.date_to.date() > ANY_DATE and self.date_from.date() > self.date_to.date():
            self.status.setText("The 'from' date must not be after the 'to' date.")
            return
        self.page_number = 1
        self.reload_list()

    def _clear(self) -> None:
        self.search_edit.clear()
        self.status_combo.setCurrentIndex(0)
        self.supplier_combo.setCurrentIndex(0)
        self.user_combo.setCurrentIndex(0)
        self.date_field_combo.setCurrentIndex(0)
        self.date_from.setDate(ANY_DATE)
        self.date_to.setDate(ANY_DATE)
        self.page_number = 1
        self.reload_list()

    def _next(self) -> None:
        if self.page_number < self.pages:
            self.page_number += 1
            self.reload_list()

    def _previous(self) -> None:
        if self.page_number > 1:
            self.page_number -= 1
            self.reload_list()
