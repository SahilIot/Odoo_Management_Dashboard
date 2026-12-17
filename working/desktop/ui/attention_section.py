"""Purchase attention section of Purchase Analytics (Stage 7B.1c).

Shows what the cached data says needs attention: orders whose expected date has passed (receipt status unknown), orders awaiting
approval for more than 7 days, RFQ / RFQ Sent orders older than 14 days, confirmed orders without an expected delivery date and open
orders without a buyer, plus a paged table with the reason for each order.

Honesty rules (all enforced by tests): approval and RFQ ages are ESTIMATES from the order date, never an approval or sent date; orders
without an order date are counted as "not assessable" and never aged; a value that is missing is shown as a dash or a plain
sentence, never as a zero; nothing is invented, ranked by a score or converted between currencies; the receipt status is never guessed.
All data comes from the two read-only API calls below, answered from the cache. A response that arrives after a newer request has
been made is ignored (generation guards).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Mapping

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.ui.charts import ColumnChart
from desktop.ui.responsive import GRID_GAP, KPI_MIN_WIDTH, ResponsiveGrid, kpi_columns, panel_columns
from desktop.ui.widgets import EmptyState, KpiCard, LoadingState, Panel, StateBanner, Themed
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]

DASH = "—"
PAGE_SIZE = 25
IST = timedelta(hours=5, minutes=30)

RULES = ("expected_date_passed", "approval_over_7_days", "rfq_over_14_days", "missing_expected_date", "missing_buyer")
RULE_LABELS = {"expected_date_passed": "Expected date passed — receipt status unknown",
               "approval_over_7_days": "Awaiting approval for more than 7 days (estimated from order date)",
               "rfq_over_14_days": "RFQ / RFQ Sent for more than 14 days (estimated from order date)",
               "missing_expected_date": "Confirmed order with no expected delivery date",
               "missing_buyer": "Open order with no assigned buyer"}
KPI_TITLES = {"expected_date_passed": "Expected date passed", "approval_over_7_days": "Approval over 7 days",
              "rfq_over_14_days": "RFQ over 14 days", "missing_expected_date": "Missing expected delivery date",
              "missing_buyer": "Orders without assigned buyer"}
KPI_SUPPORT = {"expected_date_passed": "Receipt status unknown", "approval_over_7_days": "Estimated from the order date",
               "rfq_over_14_days": "Estimated from the order date", "missing_expected_date": "Confirmed orders only",
               "missing_buyer": "Open orders only"}
KPI_WARNING = frozenset({"expected_date_passed", "approval_over_7_days", "rfq_over_14_days"})
KPI_ORDER = ("expected_date_passed", "approval_over_7_days", "rfq_over_14_days", "missing_expected_date", "missing_buyer")

RECEIPT_NOTE = ("Receipt status is unknown: receipts are not read, so an expected date that has passed does not mean the goods have not "
                "arrived. Orders are not labelled late or unreceived.")
ESTIMATE_NOTE = ("Approval and RFQ ages are estimates counted from the order date (date_order). The approval date and the date an RFQ was "
                 "sent are not available. Orders without an order date cannot be aged and are shown as not assessable.")
ORDER_NOTE = "Ordered by number of reasons, then by the largest day count, exactly as the service returns them. This is not a risk score."
NOT_CONNECTED_TEXT = "This section is not connected to the service."
PANEL_SUBTITLES = {"approval": "Orders awaiting approval, aged from the order date (estimate). The approval date is not available.",
                   "rfq": "RFQ and RFQ Sent orders, aged from the order date (estimate). The date the RFQ was sent is not available."}
TABLE_HEADERS = ("Order", "Supplier", "Buyer", "Status", "Order date (IST)", "Expected date (IST)", "Reasons for attention")
OVER_ROLE, WITHIN_ROLE = "warning", "accent"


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


def incomplete_text(reason: str, record_limit: int) -> str:
    if reason == "record_limit_reached":
        return f"the record limit ({record_limit:,}) was reached, so some orders are not included"
    if reason == "stale_cache_database_unavailable":
        return "the database could not be read, so an older cached copy is shown"
    if reason.startswith("sync_"):
        return "the last synchronisation did not finish successfully (" + reason[5:].replace("_", " ") + ")"
    return "the data may be incomplete"


def reasons_text(order) -> str:
    lines = []
    for r in order.reasons:
        label = RULE_LABELS.get(r.rule, "Needs attention")
        lines.append(f"{label}: about {r.days:,} day(s)" if r.days is not None and r.basis == "Estimated"
                     else f"{label}: {r.days:,} day(s)" if r.days is not None else label)
    return "\n".join(lines)


class AttentionSection(QWidget, Themed):
    session_expired = Signal()

    def __init__(self, tokens: Tokens, api: ApiClient | None = None, runner: TaskRunner | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self._api, self._runner = api, runner
        self.setObjectName("attention_section")
        self.setAccessibleName("Purchase attention")
        self.loaded = False
        self.loading = False
        self.requests_started = 0
        self.rule: str | None = None
        self.page = 1
        self.pages = 1
        self.total = 0
        self._generation = 0
        self._table_generation = 0
        self._pending = 0
        self._meta = None
        self._syncing_filter = False
        self._has_table = False

        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(16)

        top = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setObjectName("attention_status")
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setWordWrap(True)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setAccessibleName("Refresh purchase attention")
        self.refresh_button.clicked.connect(self.reload)
        top.addWidget(self.status_label, 1)
        top.addWidget(self.refresh_button, 0, Qt.AlignTop)
        col.addLayout(top)

        self.banners = QVBoxLayout()
        self.banners.setSpacing(8)
        col.addLayout(self.banners)
        self.notes = [StateBanner("info", RECEIPT_NOTE, tokens), StateBanner("info", ESTIMATE_NOTE, tokens)]
        for n in self.notes:
            col.addWidget(n)

        self.loading_state = LoadingState("Loading purchase attention…", tokens)
        self.loading_state.hide()
        col.addWidget(self.loading_state)

        self.cards: dict[str, KpiCard] = {}
        for key in KPI_ORDER:
            card = KpiCard(KPI_TITLES[key], DASH, tokens, KPI_SUPPORT[key], interactive=True)
            card.clicked.connect(lambda k=key: self.select_rule(k))
            self.cards[key] = card
        self.kpi_grid = ResponsiveGrid(kpi_columns, KPI_MIN_WIDTH, GRID_GAP)
        self.kpi_grid.set_widgets(list(self.cards.values()))
        col.addWidget(self.kpi_grid)

        self.panels: dict[str, Panel] = {}
        self.charts: dict[str, ColumnChart] = {}
        self.summaries: dict[str, QLabel] = {}
        self.messages: dict[str, QLabel] = {}
        for key, title in (("approval", "Approval ageing (estimated)"), ("rfq", "RFQ ageing (estimated)")):
            panel = Panel(title, tokens, PANEL_SUBTITLES[key])
            chart = ColumnChart(tokens, [], WITHIN_ROLE, None, 180)
            chart.setObjectName(f"{key}_chart")
            summary = QLabel(DASH)
            summary.setObjectName(f"{key}_summary")
            message = QLabel("")
            message.setObjectName(f"{key}_message")
            for lab in (summary, message):
                lab.setTextFormat(Qt.PlainText)
                lab.setWordWrap(True)
            message.hide()
            panel.body.addWidget(chart)
            panel.body.addWidget(summary)
            panel.body.addWidget(message)
            self.panels[key], self.charts[key], self.summaries[key], self.messages[key] = panel, chart, summary, message
        self.panel_grid = ResponsiveGrid(panel_columns, 300, 16)
        self.panel_grid.set_widgets([self.panels["approval"], self.panels["rfq"]])
        col.addWidget(self.panel_grid)

        table_panel = Panel("Orders needing attention", tokens, ORDER_NOTE)
        self.panels["table"] = table_panel
        filters = QHBoxLayout()
        reason_label = QLabel("Reason:")
        reason_label.setTextFormat(Qt.PlainText)
        self.rule_combo = QComboBox()
        self.rule_combo.setAccessibleName("Filter by reason")
        self.rule_combo.addItem("All reasons", None)
        for rule in RULES:
            self.rule_combo.addItem(KPI_TITLES[rule], rule)
        self.rule_combo.currentIndexChanged.connect(self._rule_combo_changed)
        self.prev_button = QPushButton("Previous")
        self.next_button = QPushButton("Next")
        self.page_label = QLabel(DASH)
        self.page_label.setTextFormat(Qt.PlainText)
        self.page_label.setWordWrap(True)
        self.prev_button.clicked.connect(lambda: self._go(self.page - 1))
        self.next_button.clicked.connect(lambda: self._go(self.page + 1))
        self.rule_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.rule_combo.setMinimumContentsLength(18)
        filters.addWidget(reason_label)
        filters.addWidget(self.rule_combo, 1)
        paging = QHBoxLayout()
        paging.addWidget(self.page_label, 1)
        paging.addWidget(self.prev_button)
        paging.addWidget(self.next_button)
        table_panel.body.addLayout(filters)
        table_panel.body.addLayout(paging)
        self.table_message = QLabel("")
        self.table_message.setObjectName("table_message")
        self.table_message.setTextFormat(Qt.PlainText)
        self.table_message.setWordWrap(True)
        self.table_message.hide()
        table_panel.body.addWidget(self.table_message)
        self.table = QTableWidget(0, len(TABLE_HEADERS))
        self.table.setObjectName("attention_table")
        self.table.setAccessibleName("Orders needing attention")
        self.table.setHorizontalHeaderLabels(TABLE_HEADERS)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setWordWrap(True)
        self.table.setMinimumHeight(240)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(True)
        for i in range(len(TABLE_HEADERS) - 1):
            header.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        self.table.cellClicked.connect(self._po_clicked)
        table_panel.body.addWidget(self.table)
        self.empty_state = EmptyState("Nothing to show", "", tokens)
        self.empty_state.hide()
        table_panel.body.addWidget(self.empty_state)
        col.addWidget(table_panel)

        self._set_paging()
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
        self._generation += 1
        self._table_generation += 1
        self.loading = False
        self._pending = 0
        self.loading_state.stop()
        self.loading_state.hide()
        if self.connected:
            self.refresh_button.setEnabled(True)

    # ---- loading ------------------------------------------------------------------------------------------------------------
    def reload(self) -> None:
        if not self.connected:
            return
        self._generation += 1
        self._table_generation += 1
        generation, table_generation = self._generation, self._table_generation
        rule, page = self.rule, self.page
        self.loading = True
        self.requests_started += 1
        self._pending = 2
        self.refresh_button.setEnabled(False)
        self.status_label.setText("Loading…")
        self.loading_state.show()
        self.loading_state.start()
        self._set_paging(busy=True)
        self._runner.submit(self._api.get_intelligence_attention, lambda data: self._attention_ok(generation, data),
                            lambda exc: self._attention_failed(generation, exc))
        self._runner.submit(lambda: self._api.list_intelligence_follow_up(link_base=None, rule=rule, page=page, page_size=PAGE_SIZE),
                            lambda data: self._table_ok(generation, table_generation, data),
                            lambda exc: self._table_failed(generation, table_generation, exc))

    def _load_table(self) -> None:
        """Reload only the table (filter or page change). Older answers are ignored."""
        if not self.connected:
            return
        self._table_generation += 1
        generation, table_generation = self._generation, self._table_generation
        rule, page = self.rule, self.page
        self._set_paging(busy=True)
        self._runner.submit(lambda: self._api.list_intelligence_follow_up(link_base=None, rule=rule, page=page, page_size=PAGE_SIZE),
                            lambda data: self._table_ok(generation, table_generation, data, table_only=True),
                            lambda exc: self._table_failed(generation, table_generation, exc, table_only=True))

    def _settle(self) -> None:
        self._pending -= 1
        if self._pending <= 0:
            self._pending = 0
            self.loading = False
            self.loaded = True
            self.loading_state.stop()
            self.loading_state.hide()
            self.refresh_button.setEnabled(True)
            if not self.status_label.text().startswith("Error"):
                self._update_status()

    def _update_status(self) -> None:
        self.status_label.setText(as_of_text(self._meta.as_of) if self._meta is not None else "")

    def _expired(self) -> None:
        self.session_expired.emit()

    # ---- attention (ageing) -------------------------------------------------------------------------------------------------
    def _attention_ok(self, generation: int, data) -> None:
        if generation != self._generation:
            return
        self._apply_meta(data.meta)
        for key, group, noun in (("approval", data.approval, "awaiting approval"), ("rfq", data.rfq, "RFQ / RFQ Sent")):
            self.messages[key].hide()
            self.charts[key].show()
            self.charts[key].set_items([(b.bucket, b.count, OVER_ROLE if b.over_threshold else WITHIN_ROLE) for b in group.ageing])
            parts = [f"{group.total:,} order(s) {noun}", f"over {group.threshold_days} days (estimated): {group.over_threshold:,}",
                     f"not assessable, no order date: {group.not_assessable:,}"]
            if group.future_dated:
                parts.append(f"order date in the future, not aged: {group.future_dated:,}")
            if group.oldest_days is not None:
                parts.append(f"oldest: about {group.oldest_days:,} day(s)")
            self.summaries[key].setText("  |  ".join(parts))
            self.summaries[key].show()
        self._settle()

    def _attention_failed(self, generation: int, exc: BaseException) -> None:
        if generation != self._generation:
            return
        if isinstance(exc, SessionExpired):
            self._settle()
            self._expired()
            return
        for key in ("approval", "rfq"):
            self.charts[key].set_items([])
            self.charts[key].hide()
            self.summaries[key].hide()
            self.messages[key].setText("Error: " + self._error_text(exc) + " Use Refresh to try again.")
            self.messages[key].show()
        self._show_error(exc)
        self._settle()

    # ---- table and KPI cards -------------------------------------------------------------------------------------------------
    def _table_ok(self, generation: int, table_generation: int, data, table_only: bool = False) -> None:
        if generation != self._generation or table_generation != self._table_generation:
            return
        self._apply_meta(data.meta)
        counts = data.rule_counts
        for key, card in self.cards.items():
            n = counts.get(key)
            if n is None:
                card.set_value(DASH, "Not reported by the service", "neutral")
                continue
            extra = ""
            if key in data.not_assessable:
                extra = f"; {data.not_assessable[key]:,} not assessable (no order date)"
            card.set_value(f"{n:,}", KPI_SUPPORT[key] + extra, "warning" if (key in KPI_WARNING and n > 0) else ("info" if n > 0 else "normal"))
        self._has_table = True
        self.total, self.pages = data.page.total, max(1, data.page.pages)
        self.page = min(max(1, data.page.page), self.pages)
        self.table_message.hide()
        self._fill_table(data.items)
        if not data.items:
            self.empty_state.title_label.setText("No orders to show")
            self.empty_state.text_label.setText("No purchase orders have this reason in the cached data." if self.rule
                                                else "No purchase orders have any of these reasons in the cached data.")
            self.empty_state.show()
            self.table.hide()
        else:
            self.empty_state.hide()
            self.table.show()
        self._set_paging()
        if table_only:
            self._update_status()
        else:
            self._settle()

    def _table_failed(self, generation: int, table_generation: int, exc: BaseException, table_only: bool = False) -> None:
        if generation != self._generation or table_generation != self._table_generation:
            return
        if isinstance(exc, SessionExpired):
            if not table_only:
                self._settle()
            self._expired()
            return
        for card in self.cards.values():
            card.set_value(DASH, "Could not be loaded", "neutral")
        self._fill_table([])
        self.table.hide()
        self.empty_state.hide()
        self.total = 0
        self._has_table = False
        self.table_message.setText("Error: " + self._error_text(exc) + " Use Refresh to try again.")
        self.table_message.show()
        self._set_paging()
        self._show_error(exc)
        if not table_only:
            self._settle()

    def _fill_table(self, items) -> None:
        t = self.table
        t.setRowCount(len(items))
        for row, o in enumerate(items):
            cells = [o.number or "No number", o.supplier or "No supplier", o.buyer or "Not assigned", o.state_label,
                     ist_date(o.order_date), o.expected_date or DASH, reasons_text(o)]
            for col_index, text in enumerate(cells):
                if col_index == 0:
                    from desktop.ui.purchase_detail import link_item
                    t.setItem(row, 0, link_item(text, o.id, self.tokens))
                    continue
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                if col_index == len(cells) - 1:
                    item.setToolTip("\n\n".join(r.text for r in o.reasons))
                t.setItem(row, col_index, item)
        t.resizeRowsToContents()


    def _po_clicked(self, row: int, column: int) -> None:
        """A click on the order number opens the order's detail window."""
        if column != 0:
            return
        from desktop.ui.purchase_detail import order_id_at, show_purchase_detail
        order_id = order_id_at(self.table, row)
        if order_id is not None:
            show_purchase_detail(self, order_id)

    # ---- filters and paging --------------------------------------------------------------------------------------------------
    def select_rule(self, rule: str | None) -> None:
        index = 0 if rule is None else self.rule_combo.findData(rule)
        if index < 0:
            return
        self.rule_combo.setCurrentIndex(index)          # triggers _rule_combo_changed

    def _rule_combo_changed(self, _index: int) -> None:
        if self._syncing_filter:
            return
        self.rule = self.rule_combo.currentData()
        self.page = 1
        for key, card in self.cards.items():
            card.set_selected(key == self.rule)
        if self.connected:
            self._load_table()

    def _go(self, page: int) -> None:
        if 1 <= page <= self.pages and page != self.page:
            self.page = page
            self._load_table()

    def _set_paging(self, busy: bool = False) -> None:
        self.page_label.setText(f"Page {self.page:,} of {self.pages:,}  |  {self.total:,} order(s)" if self._has_table else DASH)
        self.prev_button.setEnabled(not busy and self.page > 1)
        self.next_button.setEnabled(not busy and self.page < self.pages)
        self.rule_combo.setEnabled(not busy or not self.connected)

    # ---- banners --------------------------------------------------------------------------------------------------------------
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

    def _show_error(self, exc: BaseException) -> None:
        self.status_label.setText("Error: " + self._error_text(exc))

    @staticmethod
    def _error_text(exc: BaseException) -> str:
        return exc.message if isinstance(exc, ApiError) else "Something went wrong."

    # ---- theme -------------------------------------------------------------------------------------------------------------------
    def _restyle(self) -> None:
        t = self.tokens
        for chart in self.charts.values():
            chart.set_tokens(t)
        self.status_label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;")
        for label in (*self.summaries.values(), self.page_label):
            label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;")
        for label in (*self.messages.values(), self.table_message):
            label.setStyleSheet(f"color: {t['overdue']}; font-size: {t['font_body']}pt; background: transparent;")
