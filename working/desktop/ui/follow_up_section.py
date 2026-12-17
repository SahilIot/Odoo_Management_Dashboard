"""Follow-up section of Purchase Analytics (Stage 7B.3): who needs to be contacted, about which orders, and what to raise.

Two read-only calls, both answered from the cache:
  * people:  one row per responsible buyer (and one row for orders with no buyer) that has at least one order needing follow-up;
  * orders:  the follow-up orders of the selected person, each with the reasons the service calculated.

Honesty rules (enforced by tests): the reasons, day counts and their basis (calculated or estimated) come only from the service;
approval and RFQ ages are estimates from the order date; receipt status is never guessed and no order is called late or unreceived;
contact details do not exist in the approved data, so only names are shown. The "points to raise" are fixed, generic questions for each
reason, labelled as suggestions: they are not facts about the order and they never state a cause. A missing value is a dash.
"""
from __future__ import annotations

from typing import Mapping

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.ui.attention_section import DASH, RECEIPT_NOTE, RULES, as_of_text, incomplete_text, ist_date, reasons_text
from desktop.ui.responsive import GRID_GAP, KPI_MIN_WIDTH, ResponsiveGrid, kpi_columns
from desktop.ui.widgets import EmptyState, KpiCard, LoadingState, Panel, StateBanner, Themed
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]

PEOPLE_PAGE_SIZE = 25
ORDERS_PAGE_SIZE = 25
NO_BUYER_NAME = "No responsible buyer"
NOT_CONNECTED_TEXT = "This section is not connected to the service."
CONTACT_NOTE = ("Only names are available: phone numbers and email addresses are not part of the approved data, so none are shown. "
                "Supplier contacts are not available at all.")
POINTS_NOTE = ("Points to raise are generic questions for each reason. They are suggestions, not facts about the order, and they do not "
               "say why the situation exists.")
PEOPLE_NOTE = "Ordered by number of orders needing follow-up. People with no orders needing follow-up are not listed."
PEOPLE_HEADERS = ("Responsible buyer", "Orders", "Expected date passed", "Approval over 7 days", "RFQ over 14 days",
                  "Missing expected date", "No buyer", "Longest (days)")
ORDER_HEADERS = ("Order", "Supplier", "Status", "Order date (IST)", "Expected date (IST)", "What happened", "Points to raise")
POINTS = {
    "expected_date_passed": "Ask whether the goods have arrived and, if not, for a new delivery date.",
    "approval_over_7_days": "Ask who has to approve this order and whether it is still needed.",
    "rfq_over_14_days": "Ask whether the request for quotation was sent and whether the supplier has replied.",
    "missing_expected_date": "Ask for the expected delivery date to be recorded on the order.",
    "missing_buyer": "Decide who should own this order and assign a responsible buyer.",
}


def person_label(person) -> str:
    return person.buyer if person.buyer else NO_BUYER_NAME


def points_text(order) -> str:
    return "\n".join(POINTS[r.rule] for r in order.reasons if r.rule in POINTS)


def longest_text(person) -> str:
    return DASH if person.oldest_days is None else f"{person.oldest_days:,}"


class FollowUpSection(QWidget, Themed):
    session_expired = Signal()

    def __init__(self, tokens: Tokens, api: ApiClient | None = None, runner: TaskRunner | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self._api, self._runner = api, runner
        self.setObjectName("follow_up_section")
        self.setAccessibleName("Follow-up")
        self.loaded = False
        self.loading = False
        self.requests_started = 0
        self.people: tuple = ()
        self.selected = None                       # a FollowUpPerson, or None
        self.page = 1
        self.pages = 1
        self.total = 0
        self.orders_page = 1
        self.orders_pages = 1
        self.orders_total = 0
        self._people_generation = 0
        self._orders_generation = 0
        self._meta = None
        self._has_people = False

        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(16)

        top = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setObjectName("follow_up_status")
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setWordWrap(True)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setAccessibleName("Refresh follow-up")
        self.refresh_button.clicked.connect(self.reload)
        top.addWidget(self.status_label, 1)
        top.addWidget(self.refresh_button, 0, Qt.AlignTop)
        col.addLayout(top)

        self.banners = QVBoxLayout()
        self.banners.setSpacing(8)
        col.addLayout(self.banners)
        self.notes = [StateBanner("info", RECEIPT_NOTE, tokens), StateBanner("info", CONTACT_NOTE, tokens),
                      StateBanner("info", POINTS_NOTE, tokens)]
        for n in self.notes:
            col.addWidget(n)

        self.loading_state = LoadingState("Loading follow-up…", tokens)
        self.loading_state.hide()
        col.addWidget(self.loading_state)

        self.cards = {"people": KpiCard("People to contact", DASH, tokens, "Buyers with orders needing follow-up"),
                      "orders": KpiCard("Orders needing follow-up", DASH, tokens, "At least one reason applies"),
                      "no_buyer": KpiCard("Orders with no buyer", DASH, tokens, "Open orders nobody owns")}
        self.kpi_grid = ResponsiveGrid(kpi_columns, KPI_MIN_WIDTH, GRID_GAP)
        self.kpi_grid.set_widgets(list(self.cards.values()))
        col.addWidget(self.kpi_grid)

        # ---- people ----
        self.people_panel = Panel("People to contact", tokens, PEOPLE_NOTE)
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
        self.people_panel.body.addLayout(paging)
        self.people_message = QLabel("")
        self.people_message.setObjectName("people_message")
        self.people_message.setTextFormat(Qt.PlainText)
        self.people_message.setWordWrap(True)
        self.people_message.hide()
        self.people_panel.body.addWidget(self.people_message)
        self.people_table = self._make_table("people_table", "People to contact", PEOPLE_HEADERS, 200)
        self.people_table.itemSelectionChanged.connect(self._people_selection_changed)
        self.people_panel.body.addWidget(self.people_table)
        self.people_empty = EmptyState("Nobody to contact", "", tokens)
        self.people_empty.hide()
        self.people_panel.body.addWidget(self.people_empty)
        col.addWidget(self.people_panel)

        # ---- the selected person's orders ----
        self.orders_panel = Panel("Orders to follow up", tokens, None)
        self.orders_title = QLabel("Select a person above to see the orders to follow up.")
        self.orders_title.setObjectName("follow_up_orders_title")
        self.orders_title.setTextFormat(Qt.PlainText)
        self.orders_title.setWordWrap(True)
        self.orders_panel.body.addWidget(self.orders_title)
        opaging = QHBoxLayout()
        self.orders_page_label = QLabel(DASH)
        self.orders_page_label.setTextFormat(Qt.PlainText)
        self.orders_prev = QPushButton("Previous")
        self.orders_next = QPushButton("Next")
        self.orders_prev.clicked.connect(lambda: self._go_orders(self.orders_page - 1))
        self.orders_next.clicked.connect(lambda: self._go_orders(self.orders_page + 1))
        opaging.addWidget(self.orders_page_label, 1)
        opaging.addWidget(self.orders_prev)
        opaging.addWidget(self.orders_next)
        self.orders_panel.body.addLayout(opaging)
        self.orders_loading = LoadingState("Loading orders…", tokens)
        self.orders_loading.hide()
        self.orders_panel.body.addWidget(self.orders_loading)
        self.orders_message = QLabel("")
        self.orders_message.setObjectName("follow_up_orders_message")
        self.orders_message.setTextFormat(Qt.PlainText)
        self.orders_message.setWordWrap(True)
        self.orders_message.hide()
        self.orders_panel.body.addWidget(self.orders_message)
        self.orders_table = self._make_table("follow_up_orders_table", "Orders to follow up", ORDER_HEADERS, 220)
        self.orders_table.cellClicked.connect(self._po_clicked)
        self.orders_table.hide()
        self.orders_panel.body.addWidget(self.orders_table)
        self.orders_empty = EmptyState("No orders to show", "", tokens)
        self.orders_empty.hide()
        self.orders_panel.body.addWidget(self.orders_empty)
        col.addWidget(self.orders_panel)

        self._set_paging()
        self._set_orders_paging()
        self._restyle()
        if api is None or runner is None:
            self.status_label.setText(NOT_CONNECTED_TEXT)
            self.refresh_button.setEnabled(False)

    @staticmethod
    def _make_table(name: str, accessible: str, headers, min_height: int) -> QTableWidget:
        t = QTableWidget(0, len(headers))
        t.setObjectName(name)
        t.setAccessibleName(accessible)
        t.setHorizontalHeaderLabels(headers)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setSelectionMode(QAbstractItemView.SingleSelection)
        t.setWordWrap(True)
        t.setMinimumHeight(min_height)
        t.verticalHeader().setVisible(False)
        header = t.horizontalHeader()
        header.setStretchLastSection(True)
        for i in range(len(headers) - 1):
            header.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        return t

    # ---- page interface -----------------------------------------------------------------------------------------------------
    @property
    def connected(self) -> bool:
        return self._api is not None and self._runner is not None

    def ensure_loaded(self) -> None:
        if self.connected and not self.loaded and not self.loading and self.requests_started == 0:
            self.reload()

    def invalidate(self) -> None:
        self._people_generation += 1
        self._orders_generation += 1
        self.loading = False
        self.loading_state.stop()
        self.loading_state.hide()
        self.orders_loading.stop()
        self.orders_loading.hide()
        if self.connected:
            self.refresh_button.setEnabled(True)

    # ---- people -------------------------------------------------------------------------------------------------------------
    def reload(self) -> None:
        if not self.connected:
            return
        self._request_people()
        if self.selected is not None:
            self.orders_page = 1
            self._request_orders()

    def _request_people(self) -> None:
        self._people_generation += 1
        generation, page = self._people_generation, self.page
        self.loading = True
        self.requests_started += 1
        self.refresh_button.setEnabled(False)
        self.status_label.setText("Loading…")
        self.loading_state.show()
        self.loading_state.start()
        self._set_paging(busy=True)
        self._runner.submit(lambda: self._api.list_intelligence_follow_up_people(page=page, page_size=PEOPLE_PAGE_SIZE),
                            lambda data: self._people_ok(generation, data), lambda exc: self._people_failed(generation, exc))

    def _finish_loading(self) -> None:
        self.loading = False
        self.loaded = True
        self.loading_state.stop()
        self.loading_state.hide()
        self.refresh_button.setEnabled(True)

    def _people_ok(self, generation: int, data) -> None:
        if generation != self._people_generation:
            return
        self._apply_meta(data.meta)
        self.people = data.items
        self._has_people = True
        self.total, self.pages = data.page.total, max(1, data.page.pages)
        self.page = min(max(1, data.page.page), self.pages)
        self.cards["people"].set_value(f"{data.page.total:,}", "Buyers with orders needing follow-up", "info" if data.page.total else "normal")
        self.cards["orders"].set_value(f"{data.orders_needing_follow_up:,}", "At least one reason applies",
                                       "warning" if data.orders_needing_follow_up else "normal")
        nobody = [p for p in data.items if p.buyer_id is None]
        # the no-buyer row is last in the ordering, so it is only known once the last page is shown
        if nobody:
            self.cards["no_buyer"].set_value(f"{nobody[0].orders:,}", "Orders needing follow-up with no buyer", "warning")
        elif self.page >= self.pages:
            self.cards["no_buyer"].set_value("0", "Orders needing follow-up with no buyer", "normal")
        else:
            self.cards["no_buyer"].set_value(DASH, "Shown on the last page of the list below", "neutral")
        self.people_message.hide()
        self._fill_people()
        if not data.items:
            self.people_empty.title_label.setText("Nobody to contact")
            self.people_empty.text_label.setText("No purchase order in the cached data has a reason for follow-up.")
            self.people_empty.show()
            self.people_table.hide()
        else:
            self.people_empty.hide()
            self.people_table.show()
        self._set_paging()
        self._finish_loading()
        self._update_status()

    def _people_failed(self, generation: int, exc: BaseException) -> None:
        if generation != self._people_generation:
            return
        self._finish_loading()
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
            return
        for card in self.cards.values():
            card.set_value(DASH, "Could not be loaded", "neutral")
        self.people = ()
        self._has_people = False
        self.total = 0
        self._fill_people()
        self.people_table.hide()
        self.people_empty.hide()
        self.people_message.setText("Error: " + self._error_text(exc) + " Use Refresh to try again.")
        self.people_message.show()
        self.status_label.setText("Error: " + self._error_text(exc))
        self._set_paging()

    def _fill_people(self) -> None:
        t = self.people_table
        t.blockSignals(True)
        t.setRowCount(len(self.people))
        keep = None
        for row, p in enumerate(self.people):
            counts = p.rule_counts
            cells = [person_label(p), f"{p.orders:,}"] + [f"{counts.get(rule, 0):,}" for rule in RULES[:3]] \
                + [f"{counts.get('missing_expected_date', 0):,}", f"{counts.get('missing_buyer', 0):,}", longest_text(p)]
            for ci, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                if ci == 0 and p.buyer_note:
                    item.setToolTip(p.buyer_note)
                t.setItem(row, ci, item)
            if self.selected is not None and p.buyer_id == self.selected.buyer_id:
                keep = row
        t.resizeRowsToContents()
        if keep is not None:
            t.selectRow(keep)
        t.blockSignals(False)

    def _people_selection_changed(self) -> None:
        rows = self.people_table.selectionModel().selectedRows() if self.people_table.selectionModel() else []
        if not rows:
            return
        self.select_person(rows[0].row())

    def select_person(self, row: int) -> None:
        if not (0 <= row < len(self.people)):
            return
        self.selected = self.people[row]
        self.orders_page = 1
        if self.people_table.currentRow() != row:
            self.people_table.blockSignals(True)
            self.people_table.selectRow(row)
            self.people_table.blockSignals(False)
        if self.connected:
            self._request_orders()

    # ---- the selected person's orders ---------------------------------------------------------------------------------------
    def _request_orders(self) -> None:
        person = self.selected
        if person is None:
            return
        self._orders_generation += 1
        generation, page = self._orders_generation, self.orders_page
        self.orders_title.setText(f"Orders to follow up with: {person_label(person)}")
        self.orders_message.hide()
        self.orders_empty.hide()
        self.orders_loading.show()
        self.orders_loading.start()
        self._set_orders_paging(busy=True)
        user_id = person.buyer_id
        self._runner.submit(
            lambda: self._api.list_intelligence_follow_up(link_base=None, user_id=user_id, unassigned=user_id is None, page=page,
                                                          page_size=ORDERS_PAGE_SIZE),
            lambda data: self._orders_ok(generation, data), lambda exc: self._orders_failed(generation, exc))

    def _orders_ok(self, generation: int, data) -> None:
        if generation != self._orders_generation:
            return
        self.orders_loading.stop()
        self.orders_loading.hide()
        self._apply_meta(data.meta)
        self.orders_total, self.orders_pages = data.page.total, max(1, data.page.pages)
        self.orders_page = min(max(1, data.page.page), self.orders_pages)
        self.orders_message.hide()
        t = self.orders_table
        t.setRowCount(len(data.items))
        for row, o in enumerate(data.items):
            cells = [o.number or "No number", o.supplier or "No supplier", o.state_label, ist_date(o.order_date), o.expected_date or DASH,
                     reasons_text(o), points_text(o)]
            for ci, text in enumerate(cells):
                if ci == 0:
                    from desktop.ui.purchase_detail import link_item
                    t.setItem(row, 0, link_item(text, o.id, self.tokens))
                    continue
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                if ci == 5:
                    item.setToolTip("\n\n".join(r.text for r in o.reasons))
                t.setItem(row, ci, item)
        t.resizeRowsToContents()
        if data.items:
            self.orders_empty.hide()
            t.show()
        else:
            self.orders_empty.title_label.setText("No orders to show")
            self.orders_empty.text_label.setText("No order needing follow-up is recorded for this person in the cached data.")
            self.orders_empty.show()
            t.hide()
        self._set_orders_paging()

    def _orders_failed(self, generation: int, exc: BaseException) -> None:
        if generation != self._orders_generation:
            return
        self.orders_loading.stop()
        self.orders_loading.hide()
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
            return
        self.orders_table.setRowCount(0)
        self.orders_table.hide()
        self.orders_empty.hide()
        self.orders_total = 0
        self.orders_message.setText("Error: " + self._error_text(exc) + " Use Refresh to try again.")
        self.orders_message.show()
        self._set_orders_paging(failed=True)


    def _po_clicked(self, row: int, column: int) -> None:
        """A click on the order number opens the order's detail window."""
        if column != 0:
            return
        from desktop.ui.purchase_detail import order_id_at, show_purchase_detail
        order_id = order_id_at(self.orders_table, row)
        if order_id is not None:
            show_purchase_detail(self, order_id)

    # ---- paging -------------------------------------------------------------------------------------------------------------
    def _go(self, page: int) -> None:
        if 1 <= page <= self.pages and page != self.page and self.connected:
            self.page = page
            self._request_people()

    def _go_orders(self, page: int) -> None:
        if self.selected is not None and 1 <= page <= self.orders_pages and page != self.orders_page and self.connected:
            self.orders_page = page
            self._request_orders()

    def _set_paging(self, busy: bool = False) -> None:
        self.page_label.setText(f"Page {self.page:,} of {self.pages:,}  |  {self.total:,} people" if self._has_people else DASH)
        self.prev_button.setEnabled(not busy and self.page > 1)
        self.next_button.setEnabled(not busy and self.page < self.pages)

    def _set_orders_paging(self, busy: bool = False, failed: bool = False) -> None:
        shown = self.selected is not None and not failed and not busy
        self.orders_page_label.setText(f"Page {self.orders_page:,} of {self.orders_pages:,}  |  {self.orders_total:,} order(s)"
                                       if shown or (self.selected is not None and busy and self.orders_total) else DASH)
        self.orders_prev.setEnabled(not busy and not failed and self.orders_page > 1)
        self.orders_next.setEnabled(not busy and not failed and self.orders_page < self.orders_pages)

    # ---- banners and status ---------------------------------------------------------------------------------------------------
    def _update_status(self) -> None:
        self.status_label.setText(as_of_text(self._meta.as_of) if self._meta is not None else "")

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
            self.banners.addWidget(StateBanner("partial", "The data may be incomplete: " + "; ".join(
                incomplete_text(r, meta.record_limit) for r in others) + ".", self.tokens))

    @staticmethod
    def _error_text(exc: BaseException) -> str:
        return exc.message if isinstance(exc, ApiError) else "Something went wrong."

    # ---- theme -------------------------------------------------------------------------------------------------------------------
    def _restyle(self) -> None:
        t = self.tokens
        body = f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;"
        for label in (self.status_label, self.page_label, self.orders_page_label, self.orders_title):
            label.setStyleSheet(body)
        for label in (self.people_message, self.orders_message):
            label.setStyleSheet(f"color: {t['overdue']}; font-size: {t['font_body']}pt; background: transparent;")
