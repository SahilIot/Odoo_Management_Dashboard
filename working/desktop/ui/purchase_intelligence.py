"""Purchase Intelligence: four sections (Overview, Expected date passed, Supplier analysis, Follow-up) plus an order detail panel.

Everything comes from the backend's read-only Stage 6A endpoints through the existing API client and TaskRunner, so the GUI
never waits for the network and the page holds no credentials. Server-side paging keeps the screens small however many orders
the cache holds (20,000+). Sorting applies to the rows on the current page; the filters that change which orders are listed
are sent to the server.

Honesty rules shown in the UI: the data is cached Odoo TEST data (never live); "Expected date passed" does not say the goods
are missing (receipt status is not available); ages marked "estimated" come from the order date, not from an approval or RFQ
date; nothing is shown that the API did not send; every value is labelled with its origin (Odoo source / Calculated /
Estimated / Unavailable).
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView,
                               QLineEdit, QProgressBar, QPushButton, QScrollArea, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget,
                               QVBoxLayout, QWidget)

from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.api.intelligence_models import IntelOrder, Meta
from desktop.api.purchase_models import LINK_UNAVAILABLE_TEXT, validate_record_link
from desktop.ui.pages import plain_label
from desktop.ui.purchase_page import PurchaseDashboardPage, default_opener
from desktop.workers import TaskRunner

BUSINESS_TZ = timezone(timedelta(hours=5, minutes=30), "Asia/Kolkata")
PAGE_SIZE = 50
LATE_HEADING = "Expected date passed — receipt status unknown"
LATE_NOTE = ("This list shows confirmed orders (state Purchase Order) whose expected delivery date is before today in Asia/Kolkata. "
             "The data does not confirm whether the goods have been received: receipt status is not available. "
             "These orders are not definitively late.")
COMPARE_HINT = "Select an order to see its details."
CACHE_NOTE = "Cached Odoo TEST data from the last synchronisation, not a live Odoo query."
RULE_LABELS = {
    "expected_date_passed": LATE_HEADING,
    "approval_over_7_days": "To Approve for more than 7 days (estimated from the order date)",
    "rfq_over_14_days": "RFQ / RFQ Sent for more than 14 days (estimated from the order date)",
    "missing_buyer": "No responsible buyer assigned",
    "missing_expected_date": "Confirmed order without an expected delivery date",
}
RULE_SHORT = {"expected_date_passed": "Expected date passed", "approval_over_7_days": "To Approve > 7 days (est.)",
              "rfq_over_14_days": "RFQ > 14 days (est.)", "missing_buyer": "No buyer",
              "missing_expected_date": "No expected date"}
REASON_TEXT = {
    "record_limit_reached": "Incomplete: the cache holds more orders than the display limit, so counts and totals are partial.",
    "stale_cache_database_unavailable": "The database could not be read. An earlier cached result is shown (see its age).",
    "sync_never_synced": "No synchronisation has been recorded, so the data may be missing or empty.",
    "sync_running": "A synchronisation is running; the data may change when it finishes.",
    "sync_partial": "The last synchronisation was incomplete (a limit was reached); orders may be missing.",
    "sync_failed": "The last synchronisation failed; data is from earlier runs and may be out of date.",
    "sync_interrupted": "The last synchronisation did not finish; data is from earlier runs and may be out of date.",
}
UNAVAILABLE_HEADING = "Not available with the current approved field scope"


# ---- formatting ---------------------------------------------------------------------------------------------------------------
def business_time(value: str | None, *, with_time: bool = True) -> str:
    if not value:
        return "-"
    try:
        local = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(BUSINESS_TZ)
    except ValueError:
        return "-"
    return local.strftime("%Y-%m-%d %H:%M" if with_time else "%Y-%m-%d")


def local_time(value: str | None) -> str:
    if not value:
        return "never"
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return "unknown"


def amount(value: str | None) -> str:
    if value is None:
        return "-"
    try:
        number = Decimal(value)
    except InvalidOperation:
        return "-"
    return f"{number:,.2f}" if number.is_finite() else "-"


def money_text(rows) -> str:
    """'EUR 653.00 (6 orders); USD 177.50 (4 orders)': one entry per currency, never added together."""
    if not rows:
        return "-"
    return "; ".join(f"{r.currency} {amount(r.total)} ({r.orders})" + (f" +{r.orders_without_amount} without amount" if r.orders_without_amount else "")
                     for r in rows)


def meta_lines(meta: Meta) -> tuple[str, str]:
    """(information line, warning text or ''). The warning is empty only when the data is complete and fresh."""
    age = f"{meta.age_seconds} s" if meta.age_seconds < 120 else f"{meta.age_seconds // 60} min"
    info = (f"{CACHE_NOTE}  Data synchronised: {local_time(meta.as_of)}.  Business time zone: {meta.timezone}, "
            f"today = {meta.business_today}.  Result cache: {meta.cache_state} ({age} old).")
    warnings = [REASON_TEXT.get(r, f"Incomplete data ({r}).") for r in meta.incomplete_reasons]
    if meta.truncated and meta.record_limit:
        warnings = [w.replace("the display limit", f"the display limit of {meta.record_limit:,}") for w in warnings]
    return info, "  ".join(warnings)


# ---- table helpers ------------------------------------------------------------------------------------------------------------
class SortItem(QTableWidgetItem):
    """A cell that sorts by a number or text key instead of its displayed text; empty values sort last."""

    def __init__(self, text: str, key=None, *, right: bool = False):
        super().__init__(text)
        self._key = key if key is not None else text.casefold()
        if right:
            self.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

    def __lt__(self, other) -> bool:
        a, b = self._key, getattr(other, "_key", None)
        try:
            return a < b
        except TypeError:
            return str(a) < str(b)


def make_table(headers, stretch: int | None = None, name: str = "table") -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setObjectName(name)
    table.setHorizontalHeaderLabels(list(headers))
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.setAlternatingRowColors(True)
    table.verticalHeader().setVisible(False)
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeToContents)
    header.setStretchLastSection(False)
    if stretch is not None:
        header.setSectionResizeMode(stretch, QHeaderView.Interactive)      # the main text column: wide by default, user-resizable
        table.setProperty("wide_column", stretch)
        table.setColumnWidth(stretch, 200)
    header.setSortIndicator(-1, Qt.AscendingOrder)        # no column sorted until the user clicks one: the server's ranking is kept
    table.setSortingEnabled(True)
    return table


def fill_table(table: QTableWidget, rows: list[list]) -> None:
    """Replace the rows. Each cell is a ``SortItem``; sorting is paused while filling so rows do not move."""
    table.setSortingEnabled(False)
    table.clearContents()
    table.setRowCount(len(rows))
    for r, cells in enumerate(rows):
        for c, item in enumerate(cells):
            table.setItem(r, c, item)
    table.setSortingEnabled(True)
    if rows:
        table.resizeColumnsToContents()                       # widths follow the data, not the empty table
        wide = table.property("wide_column")
        if wide is not None:
            table.setColumnWidth(wide, max(table.columnWidth(wide), 200))


def cell(text: str, key=None, *, right: bool = False, data=None) -> SortItem:
    item = SortItem(text, key, right=right)
    if data is not None:
        item.setData(Qt.UserRole, data)
    return item


def num(value: int | None) -> tuple:
    """Sort key for an optional number: missing values go last."""
    return (value is None, value if value is not None else 0)


def hide_unmatched(table: QTableWidget, text: str) -> int:
    """Hide the rows (on this page) that do not contain ``text`` in any cell. Returns the number of visible rows."""
    needle = text.strip().casefold()
    shown = 0
    for r in range(table.rowCount()):
        hit = not needle or any((table.item(r, c) is not None and needle in table.item(r, c).text().casefold())
                                for c in range(table.columnCount()))
        table.setRowHidden(r, not hit)
        shown += hit
    return shown


# ---- shared state -------------------------------------------------------------------------------------------------------------
class IntelContext:
    """What every section shares: the API client, the runner and the lazily fetched web link base and filter options."""

    def __init__(self, api: ApiClient, runner: TaskRunner, opener: Callable[[str], bool]):
        self.api, self.runner, self.opener = api, runner, opener
        self.link_base: str | None = None
        self.link_message: str | None = None
        self.suppliers: tuple = ()
        self.users: tuple = ()
        self._ready = False
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self._ready = False

    def prepare(self) -> None:
        """Worker thread. One summary call for the backend's web address and one for the filter lists; failures other
        than an expired session only disable links / leave the filter lists empty."""
        with self._lock:
            if self._ready:
                return
            try:
                link = self.api.get_purchase_summary().link
                self.link_base, self.link_message = link.base, link.message
            except SessionExpired:
                raise
            except Exception:
                self.link_base, self.link_message = None, None
            try:
                options = self.api.get_purchase_options()
                self.suppliers, self.users = options.suppliers, options.users
            except SessionExpired:
                raise
            except Exception:
                self.suppliers, self.users = (), ()
            self._ready = True


# ---- order detail panel -------------------------------------------------------------------------------------------------------
class OrderDetailPanel(QGroupBox):
    """Facts about the selected order, where each one comes from, what is calculated or estimated, and what is unavailable."""

    FIELDS = (("number", "PO number"), ("supplier", "Supplier"), ("buyer", "Responsible buyer"), ("order_date", "Order date"),
              ("expected_date", "Expected delivery date"), ("state", "State"), ("amount", "Amount"), ("last_updated", "Last updated in Odoo"))

    def __init__(self, ctx: IntelContext, parent: QWidget | None = None):
        super().__init__("Order details", parent)
        self.setObjectName("detail_panel")
        self._ctx = ctx
        self._order: IntelOrder | None = None
        self.values: dict[str, object] = {}
        form = QFormLayout()
        for key, label in self.FIELDS:
            value = plain_label("-", object_name=f"detail_{key}")
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            value.setWordWrap(True)
            form.addRow(plain_label(label + ":"), value)
            self.values[key] = value
        self.age_title = plain_label("Calculated and estimated information", object_name="detail_age_title", bold=False)
        self.age_text = plain_label("", object_name="detail_age")
        self.prov_title = plain_label("Data provenance", object_name="detail_provenance_title")
        self.prov_text = plain_label("", object_name="detail_provenance")
        self.na_title = plain_label(UNAVAILABLE_HEADING, object_name="detail_unavailable_title")
        self.na_text = plain_label("", object_name="detail_unavailable")
        self.open_button = QPushButton("Open in Odoo ↗")
        self.open_button.setObjectName("detail_open_button")
        self.open_button.clicked.connect(self.open_in_odoo)
        self.hint = plain_label(COMPARE_HINT, object_name="detail_hint")
        for w in (self.hint, self.age_text, self.prov_text, self.na_text):
            w.setWordWrap(True)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        body = QWidget()
        inner = QVBoxLayout(body)
        inner.addWidget(self.hint)
        inner.addLayout(form)
        for w in (self.age_title, self.age_text, self.prov_title, self.prov_text, self.na_title, self.na_text):
            inner.addWidget(w)
        inner.addStretch(1)
        scroll = QScrollArea()                                   # long provenance / unavailable lists scroll instead of being clipped
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        layout = QVBoxLayout(self)
        layout.addWidget(scroll, 1)
        layout.addWidget(self.open_button)
        self.setMinimumWidth(300)
        self.setMaximumWidth(380)
        self.clear()

    def clear(self) -> None:
        self._order = None
        self.hint.setText(COMPARE_HINT)
        for w in self.values.values():
            w.setText("-")
        for w in (self.age_title, self.age_text, self.prov_title, self.prov_text, self.na_title, self.na_text):
            w.setVisible(False)
        self.open_button.setEnabled(False)

    def show_order(self, order: IntelOrder, provenance: dict, unavailable, *, age_lines: list[str]) -> None:
        self._order = order
        self.hint.setText("")
        v = self.values
        v["number"].setText(order.number or "-")
        v["supplier"].setText(order.supplier or "No supplier in Odoo")
        v["buyer"].setText(order.buyer or "No responsible buyer assigned in Odoo")
        v["order_date"].setText(business_time(order.order_date) + " (Asia/Kolkata)" if order.order_date else "-")
        expected = order.expected_date or (business_time(order.expected_arrival, with_time=False) if order.expected_arrival else None)
        v["expected_date"].setText(f"{expected} (Asia/Kolkata date)" if expected else "No expected delivery date in Odoo")
        v["state"].setText(order.state_label)
        v["amount"].setText(f"{amount(order.amount_total)} {order.currency or ''}".strip() if order.amount_total is not None else "-")
        v["last_updated"].setText(business_time(order.last_updated) + " (display only; never used as an age)" if order.last_updated else "-")
        self.age_text.setText("\n".join(age_lines) if age_lines else "None for this order in this view.")
        self.prov_text.setText("\n".join(f"{name}: {source}" for name, source in provenance.items()))
        self.na_text.setText("\n".join(f"{u.item}: {u.reason}" for u in unavailable) or "-")
        for w in (self.age_title, self.age_text, self.prov_title, self.prov_text, self.na_title, self.na_text):
            w.setVisible(True)
        enabled = order.link is not None
        self.open_button.setEnabled(enabled)
        self.open_button.setToolTip("Opens this Purchase Order in your default browser." if enabled
                                    else (self._ctx.link_message or "The Odoo web address is not configured, or the link could not be verified."))

    def open_in_odoo(self) -> bool:
        order = self._order
        if order is None:
            return False
        checked = validate_record_link(order.link, order.id, self._ctx.link_base)
        if checked is None:
            self.hint.setText("The link was not opened: " + LINK_UNAVAILABLE_TEXT)
            return False
        return bool(self._ctx.opener(checked))


def age_lines(order: IntelOrder) -> list[str]:
    lines = []
    if order.days_elapsed is not None:
        lines.append(f"{order.days_elapsed} day(s) since the expected date (Calculated). Receipt status: Unavailable.")
    for r in order.reasons:
        suffix = f" [{r.basis}" + (f", {r.days} day(s)" if r.days is not None else "") + "]"
        lines.append(f"{RULE_LABELS.get(r.rule, r.rule)}{suffix}\n    {r.text}")
    if order.buyer_note:
        lines.append(order.buyer_note)
    if order.supplier_contact:
        lines.append(f"Supplier contact details: {order.supplier_contact} (not in the approved data; none are shown).")
    return lines


# ---- section base -------------------------------------------------------------------------------------------------------------
class Section(QWidget):
    """Loads once when first shown (and on Refresh), on a worker thread; shows loading, empty, error and stale-cache states."""

    session_expired = Signal()
    TITLE = ""

    def __init__(self, ctx: IntelContext, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.loaded = False
        self.loading = False
        self.page_number = 1
        self.pages = 1
        self._generation = 0
        self.requests_started = 0
        self.info = plain_label("", object_name="info_line")
        self.warning = plain_label("", object_name="warning_line", bold=True)
        self.warning.setStyleSheet("color: #b00020;")
        self.warning.hide()
        self.status = plain_label("", object_name="status")
        self.progress = QProgressBar()
        self.progress.setObjectName("progress")
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.hide()
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setObjectName("refresh_button")
        self.refresh_button.clicked.connect(self.refresh)
        self.prev_button = QPushButton("Previous")
        self.prev_button.setObjectName("prev_button")
        self.next_button = QPushButton("Next")
        self.next_button.setObjectName("next_button")
        self.page_label = plain_label("", object_name="page_label")
        self.prev_button.clicked.connect(lambda: self._turn(-1))
        self.next_button.clicked.connect(lambda: self._turn(+1))
        self.pager = QHBoxLayout()
        for w in (self.prev_button, self.next_button):
            self.pager.addWidget(w)
        self.pager.addWidget(self.page_label, 1)
        self._set_paging(False)

    # to be provided by sections
    def fetch(self):
        raise NotImplementedError

    def render(self, data) -> None:
        raise NotImplementedError

    # ---- loading -----------------------------------------------------------------------------------------------------------
    def ensure_loaded(self) -> None:
        if not self.loaded and not self.loading:
            self.reload()

    def refresh(self) -> None:
        self.ctx.reset()
        self.reload()

    def invalidate(self) -> None:
        self._generation += 1
        self.loading = False

    def reload(self) -> None:
        self._generation += 1
        generation = self._generation
        self.loading = True
        self.requests_started += 1
        self.progress.show()
        self.refresh_button.setEnabled(False)
        self._set_paging(False)
        self.status.setText("Loading...")

        def work():
            self.ctx.prepare()
            return self.fetch()

        self.ctx.runner.submit(work, lambda data: self._deliver(generation, data), lambda exc: self._failed(generation, exc))

    def _finish(self) -> None:
        self.loading = False
        self.progress.hide()
        self.refresh_button.setEnabled(True)

    def _deliver(self, generation: int, data) -> None:
        if generation != self._generation:
            return
        self._finish()
        self.loaded = True
        self.status.setText("")
        self.render(data)
        self._set_paging(True)

    def _failed(self, generation: int, exc: BaseException) -> None:
        if generation != self._generation:
            return
        self._finish()
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
            return
        self.on_error()
        self.status.setText("Error: " + (exc.message if isinstance(exc, ApiError) else "Something went wrong. Please try again.")
                            + "  Use Refresh to try again.")

    def on_error(self) -> None:
        """Hook: clear the tables so no old rows are mistaken for current data."""

    # ---- shared rendering ----------------------------------------------------------------------------------------------------
    def show_meta(self, meta: Meta) -> None:
        info, warn = meta_lines(meta)
        self.info.setText(info)
        self.warning.setText(warn)
        self.warning.setVisible(bool(warn))

    def set_pager(self, page) -> None:
        self.page_number = max(page.page, 1)
        self.pages = max(page.pages, 1)
        self.page_label.setText(f"Page {self.page_number} of {self.pages}  |  {page.total:,} item(s)")

    def _set_paging(self, enabled: bool) -> None:
        self.prev_button.setEnabled(enabled and self.page_number > 1)
        self.next_button.setEnabled(enabled and self.page_number < self.pages)

    def _turn(self, step: int) -> None:
        target = self.page_number + step
        if 1 <= target <= self.pages:
            self.page_number = target
            self.reload()

    def _combo_suppliers(self, combo: QComboBox) -> None:
        keep = combo.currentData()
        combo.clear()
        combo.addItem("All suppliers", None)
        for sid, name in self.ctx.suppliers:
            combo.addItem(name, sid)
        combo.setCurrentIndex(max(combo.findData(keep), 0) if keep is not None else 0)

    def _combo_buyers(self, combo: QComboBox) -> None:
        keep = combo.currentData()
        combo.clear()
        combo.addItem("All buyers", None)
        combo.addItem("No buyer assigned", "unassigned")
        for uid, name in self.ctx.users:
            combo.addItem(name, uid)
        combo.setCurrentIndex(max(combo.findData(keep), 0) if keep is not None else 0)

    @staticmethod
    def _buyer_filter(combo: QComboBox) -> dict:
        data = combo.currentData()
        return {"user_id": data if isinstance(data, int) else None, "unassigned": data == "unassigned"}


# ---- A. overview --------------------------------------------------------------------------------------------------------------
class OverviewSection(Section):
    TITLE = "Overview"

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.cards: dict[str, tuple] = {}
        grid = QGridLayout()
        for col, (key, title) in enumerate((("total", "Total purchase orders"), ("open", "Open purchase orders"),
                                            ("unassigned", "Orders without an assigned buyer"),
                                            ("missing_date", "Orders missing an expected delivery date"),
                                            ("passed", LATE_HEADING))):
            frame = QFrame()
            frame.setFrameShape(QFrame.StyledPanel)
            inner = QVBoxLayout(frame)
            value = plain_label("-", object_name=f"kpi_{key}_value", bold=True)
            sub = plain_label("", object_name=f"kpi_{key}_sub")
            inner.addWidget(plain_label(title, object_name=f"kpi_{key}_title"))
            inner.addWidget(value)
            inner.addWidget(sub)
            grid.addWidget(frame, 0, col)
            self.cards[key] = (value, sub)
        self.states = make_table(("State", "Group", "Open?", "Orders"), stretch=0, name="states_table")
        self.ageing = make_table(("Days past the expected date", "Orders", "Share"), stretch=0, name="ageing_table")
        self.currency = make_table(("Currency", "Confirmed orders", "Confirmed value", "Open confirmed orders", "Open confirmed value",
                                    "Expected date passed (orders)", "Expected date passed (value)"), stretch=0, name="currency_table")
        self.currency_note = plain_label("", object_name="currency_note")
        self.passed_note = plain_label("", object_name="passed_note")
        self.unavailable = plain_label("", object_name="unavailable_note")
        self.provenance = plain_label("", object_name="provenance_note")
        for t in (self.states, self.ageing, self.currency):
            t.setMinimumHeight(120)
        box = QHBoxLayout()
        left, right = QVBoxLayout(), QVBoxLayout()
        left.addWidget(plain_label("Orders by state", object_name="states_title"))
        left.addWidget(self.states)
        right.addWidget(plain_label("Ageing: " + LATE_HEADING, object_name="ageing_title"))
        right.addWidget(self.ageing)
        right.addWidget(self.passed_note)
        box.addLayout(left, 1)
        box.addLayout(right, 1)
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(plain_label("Purchase overview", object_name="section_title", bold=True), 1)
        top.addWidget(self.refresh_button)
        layout.addLayout(top)
        for w in (self.info, self.warning):
            layout.addWidget(w)
        layout.addLayout(grid)
        layout.addLayout(box, 1)
        layout.addWidget(plain_label("Monetary totals by currency (never converted)", object_name="currency_title"))
        layout.addWidget(self.currency)
        for w in (self.currency_note, self.provenance, self.unavailable, self.progress, self.status):
            layout.addWidget(w)

    def fetch(self):
        return self.ctx.api.get_intelligence_overview()

    def on_error(self) -> None:
        for t in (self.states, self.ageing, self.currency):
            fill_table(t, [])
        for value, sub in self.cards.values():
            value.setText("-")
            sub.setText("")

    def render(self, o) -> None:
        self.show_meta(o.meta)
        c = self.cards
        c["total"][0].setText(f"{o.total:,}")
        c["total"][1].setText("Calculated from cached orders")
        c["open"][0].setText(f"{o.open:,}")
        c["open"][1].setText(f"of which confirmed (Purchase Order): {o.open_confirmed:,}")
        c["unassigned"][0].setText(f"{o.unassigned_all:,}")
        c["unassigned"][1].setText(f"open orders: {o.unassigned_open:,}")
        c["missing_date"][0].setText(f"{o.missing_all:,}")
        c["missing_date"][1].setText(f"open: {o.missing_open:,}; confirmed open: {o.missing_confirmed_open:,}")
        c["passed"][0].setText(f"{o.passed_count:,}")
        c["passed"][1].setText(f"largest: {o.passed_max_days} day(s). Receipt status unavailable.")
        fill_table(self.states, [[cell(s.label, data=s.state), cell(s.group), cell("Yes" if s.is_open else "No"),
                                  cell(f"{s.count:,}", s.count, right=True)] for s in o.by_state])
        top = max((a.count for a in o.ageing), default=0)
        rows = []
        for a in o.ageing:
            share = f"{(100 * a.count / o.passed_count):.0f}%" if o.passed_count else "0%"
            rows.append([cell(a.bucket, a.min_days), cell(f"{a.count:,}", a.count, right=True), cell(share, a.count, right=True)])
        fill_table(self.ageing, rows)
        self.ageing.setSortingEnabled(False)                  # the bars are cell widgets; they do not move with sorted rows
        for r, a in enumerate(o.ageing):                       # a visible bar next to the numbers (width relative to the largest bucket)
            bar = QProgressBar()
            bar.setRange(0, max(top, 1))
            bar.setValue(a.count)
            bar.setTextVisible(False)
            bar.setMaximumHeight(10)
            bar.setObjectName(f"ageing_bar_{r}")
            self.ageing.setCellWidget(r, 2, bar)
        fill_table(self.currency, [[cell(t.currency), cell(f"{t.confirmed_orders:,}", t.confirmed_orders, right=True),
                                    cell(amount(t.confirmed_total), float(t.confirmed_total or 0), right=True),
                                    cell(f"{t.open_confirmed_orders:,}", t.open_confirmed_orders, right=True),
                                    cell(amount(t.open_confirmed_total), float(t.open_confirmed_total or 0), right=True),
                                    cell(f"{t.expected_date_passed_orders:,}", t.expected_date_passed_orders, right=True),
                                    cell(amount(t.expected_date_passed_total), float(t.expected_date_passed_total or 0), right=True)]
                                   for t in o.currency_totals])
        skipped = sum(t.without_amount for t in o.currency_totals)
        self.currency_note.setText("Confirmed = Purchase Order and Locked. Open confirmed = Purchase Order only. Values are kept per currency and never "
                                   "converted or added across currencies."
                                   + (f" {skipped} order(s) have no amount and are counted but not added." if skipped else ""))
        self.passed_note.setText(o.passed_note)
        self.provenance.setText("Origin of the figures: counts, ageing and totals are Calculated from cached Odoo fields. Receipt status is Unavailable.")
        self.unavailable.setText(UNAVAILABLE_HEADING + ": " + "; ".join(u.item for u in o.unavailable))


# ---- B. expected date passed ----------------------------------------------------------------------------------------------------
LATE_HEADERS = ("PO number", "Supplier", "Responsible buyer", "Order date", "Expected delivery date", "Days elapsed", "Order value",
                "Currency", "State")


class LateSection(Section):
    TITLE = LATE_HEADING

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.listing = None
        self._by_id: dict[int, IntelOrder] = {}
        self.heading = plain_label(LATE_HEADING, object_name="late_heading", bold=True)
        self.note = plain_label(LATE_NOTE, object_name="late_note")
        self.summary = plain_label("", object_name="late_summary")
        self.supplier_combo, self.buyer_combo = QComboBox(), QComboBox()
        self.supplier_combo.setObjectName("supplier_combo")
        self.buyer_combo.setObjectName("buyer_combo")
        self.min_days = QSpinBox()
        self.min_days.setObjectName("min_days")
        self.min_days.setRange(1, 100000)
        self.min_days.setPrefix("At least ")
        self.min_days.setSuffix(" day(s)")
        self.quick = QLineEdit()
        self.quick.setObjectName("quick_filter")
        self.quick.setPlaceholderText("Filter this page (PO number, supplier, buyer)")
        self.apply_button = QPushButton("Apply filters")
        self.apply_button.setObjectName("apply_button")
        self.clear_button = QPushButton("Clear")
        self.clear_button.setObjectName("clear_button")
        self._combo_suppliers(self.supplier_combo)
        self._combo_buyers(self.buyer_combo)
        self.table = make_table(LATE_HEADERS, stretch=1)
        self.detail = OrderDetailPanel(ctx)
        self.apply_button.clicked.connect(self._apply)
        self.clear_button.clicked.connect(self._clear)
        self.quick.textChanged.connect(lambda t: hide_unmatched(self.table, t))
        self.table.itemSelectionChanged.connect(self._selected)
        filters = QHBoxLayout()
        for w in (self.supplier_combo, self.buyer_combo, self.min_days, self.apply_button, self.clear_button, self.refresh_button):
            filters.addWidget(w)
        splitter = QSplitter(Qt.Horizontal)
        left = QWidget()
        lay = QVBoxLayout(left)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.quick)
        lay.addWidget(self.table, 1)
        lay.addLayout(self.pager)
        splitter.addWidget(left)
        splitter.addWidget(self.detail)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout = QVBoxLayout(self)
        for w in (self.heading, self.note, self.info, self.warning, self.summary):
            layout.addWidget(w)
        layout.addLayout(filters)
        layout.addWidget(self.progress)
        layout.addWidget(self.status)
        layout.addWidget(splitter, 1)

    def current_filters(self) -> dict:
        return {"supplier_id": self.supplier_combo.currentData(), **self._buyer_filter(self.buyer_combo), "min_days": self.min_days.value()}

    def fetch(self):
        return self.ctx.api.list_intelligence_late(link_base=self.ctx.link_base, page=self.page_number, page_size=PAGE_SIZE,
                                                   **self.current_filters())

    def _apply(self) -> None:
        self.page_number = 1
        self.reload()

    def _clear(self) -> None:
        self.supplier_combo.setCurrentIndex(0)
        self.buyer_combo.setCurrentIndex(0)
        self.min_days.setValue(1)
        self.quick.clear()
        self._apply()

    def on_error(self) -> None:
        fill_table(self.table, [])
        self.detail.clear()
        self.summary.setText("")

    def render(self, listing) -> None:
        self.listing = listing
        self._combo_suppliers(self.supplier_combo)
        self._combo_buyers(self.buyer_combo)
        self.show_meta(listing.meta)
        self.set_pager(listing.page)
        self._by_id = {o.id: o for o in listing.items}
        rows = [[cell(o.number or "-", data=o.id), cell(o.supplier or "-"), cell(o.buyer or "No buyer"),
                 cell(business_time(o.order_date, with_time=False), o.order_date or ""),
                 cell(o.expected_date or "-", o.expected_date or ""), cell(f"{o.days_elapsed:,}", num(o.days_elapsed), right=True),
                 cell(amount(o.amount_total), float(o.amount_total) if o.amount_total else 0.0, right=True), cell(o.currency or "-"),
                 cell(o.state_label)] for o in listing.items]
        fill_table(self.table, rows)
        self.detail.clear()
        hide_unmatched(self.table, self.quick.text())
        total = listing.page.total
        if total == 0:
            filtered = any(v not in (None, False, 1) for v in self.current_filters().values())
            self.status.setText("No orders match the current filters." if filtered else
                                "No confirmed orders have an expected date before today in the cached data.")
            self.summary.setText("")
        else:
            self.summary.setText(f"{total:,} order(s) with the expected date passed; largest {listing.max_days} day(s). "
                                 f"Value (per currency, not converted): {money_text(listing.currency_totals)}. "
                                 "Sorting applies to the rows on this page.")

    def _selected(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows or self.listing is None:
            return
        order = self._by_id.get(self.table.item(rows[0].row(), 0).data(Qt.UserRole))
        if order is not None:
            self.detail.show_order(order, self.listing.provenance, self.listing.unavailable, age_lines=age_lines(order))


# ---- C. supplier analysis -----------------------------------------------------------------------------------------------------------
SUPPLIER_HEADERS = ("Rank", "Supplier", "Open purchase orders", "Confirmed open", "RFQ / RFQ Sent", "To Approve",
                    "Expected date passed", "Pending value (open orders, per currency)")
SUPPLIER_ORDER_HEADERS = ("PO number", "Buyer", "Order date", "Expected arrival", "State", "Amount", "Currency")


class SupplierSection(Section):
    TITLE = "Supplier analysis"

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.listing = None
        self._rows: dict[int, object] = {}
        self._orders: dict[int, IntelOrder] = {}
        self._selected_supplier: tuple[int, str] | None = None
        self.summary = plain_label("", object_name="supplier_summary")
        self.quick = QLineEdit()
        self.quick.setObjectName("quick_filter")
        self.quick.setPlaceholderText("Filter this page by supplier name")
        self.table = make_table(SUPPLIER_HEADERS, stretch=1, name="supplier_table")
        self.orders_title = plain_label("Select a supplier to list its open purchase orders.", object_name="orders_title", bold=False)
        self.orders_status = plain_label("", object_name="orders_status")
        self.orders_table = make_table(SUPPLIER_ORDER_HEADERS, stretch=0, name="supplier_orders_table")
        self.detail = OrderDetailPanel(ctx)
        self.quick.textChanged.connect(lambda t: hide_unmatched(self.table, t))
        self.table.itemSelectionChanged.connect(self._supplier_selected)
        self.orders_table.itemSelectionChanged.connect(self._order_selected)
        self._orders_generation = 0
        splitter = QSplitter(Qt.Vertical)
        top = QWidget()
        tl = QVBoxLayout(top)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.addWidget(self.quick)
        tl.addWidget(self.table, 1)
        tl.addLayout(self.pager)
        bottom = QSplitter(Qt.Horizontal)
        ow = QWidget()
        ol = QVBoxLayout(ow)
        ol.setContentsMargins(0, 0, 0, 0)
        for w in (self.orders_title, self.orders_status):
            ol.addWidget(w)
        ol.addWidget(self.orders_table, 1)
        bottom.addWidget(ow)
        bottom.addWidget(self.detail)
        splitter.addWidget(top)
        splitter.addWidget(bottom)
        layout = QVBoxLayout(self)
        head = QHBoxLayout()
        head.addWidget(plain_label("Supplier analysis: open purchase orders by supplier", object_name="section_title", bold=True), 1)
        head.addWidget(self.refresh_button)
        layout.addLayout(head)
        for w in (self.info, self.warning, self.summary, self.progress, self.status):
            layout.addWidget(w)
        layout.addWidget(splitter, 1)

    def fetch(self):
        return self.ctx.api.list_intelligence_suppliers(page=self.page_number, page_size=PAGE_SIZE)

    def on_error(self) -> None:
        fill_table(self.table, [])
        fill_table(self.orders_table, [])
        self.detail.clear()

    def render(self, listing) -> None:
        self.listing = listing
        self.show_meta(listing.meta)
        self.set_pager(listing.page)
        self._rows = {i: r for i, r in enumerate(listing.items)}
        rows = []
        for i, r in enumerate(listing.items):
            first = max((float(m.total) for m in r.currency_totals), default=0.0)
            rows.append([cell(str(r.rank), r.rank, right=True, data=i), cell(r.name or "No supplier in Odoo"),
                         cell(f"{r.open_orders:,}", r.open_orders, right=True), cell(f"{r.confirmed_open_orders:,}", r.confirmed_open_orders, right=True),
                         cell(f"{r.draft_orders:,}", r.draft_orders, right=True), cell(f"{r.pending_approval_orders:,}", r.pending_approval_orders, right=True),
                         cell(f"{r.expected_date_passed_orders:,}", r.expected_date_passed_orders, right=True),
                         cell(money_text(r.currency_totals), first)])
        fill_table(self.table, rows)
        fill_table(self.orders_table, [])
        self.detail.clear()
        self.orders_title.setText("Select a supplier to list its open purchase orders.")
        self.orders_status.setText("")
        hide_unmatched(self.table, self.quick.text())
        p = listing.page
        self.summary.setText(f"{listing.total_suppliers:,} supplier(s) with open orders, {listing.open_orders:,} open order(s) in total"
                             + (f", {listing.open_orders_without_supplier:,} of them without a supplier in Odoo" if listing.open_orders_without_supplier else "")
                             + ". Ranked by number of open orders. Open = every state except Locked and Cancelled. "
                             "Supplier contact details are not available. Sorting applies to the rows on this page.")
        if p.total == 0:
            self.status.setText("There are no open purchase orders in the cached data.")

    # ---- drill-down: the supplier's open orders (existing read-only /purchases list; same cache) -----------------------------------
    def _supplier_selected(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        row = self._rows.get(self.table.item(rows[0].row(), 0).data(Qt.UserRole))
        if row is None:
            return
        if row.supplier_id is None:
            self._selected_supplier = None
            fill_table(self.orders_table, [])
            self.detail.clear()
            self.orders_title.setText("Open orders without a supplier")
            self.orders_status.setText("These orders have no supplier in Odoo, so they cannot be listed by supplier.")
            return
        self._selected_supplier = (row.supplier_id, row.name or "")
        self._load_orders(row.supplier_id, row.name or "")

    def _load_orders(self, supplier_id: int, name: str) -> None:
        self._orders_generation += 1
        generation = self._orders_generation
        self.orders_title.setText(f"Open purchase orders of {name}")
        self.orders_status.setText("Loading...")
        self.requests_started += 1
        fetch = lambda: self.ctx.api.list_purchases(group="open", supplier_id=supplier_id, page=1, page_size=PAGE_SIZE)
        self.ctx.runner.submit(fetch, lambda data: self._orders_loaded(generation, data), lambda exc: self._orders_failed(generation, exc))

    def _orders_failed(self, generation: int, exc: BaseException) -> None:
        if generation != self._orders_generation:
            return
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
            return
        fill_table(self.orders_table, [])
        self.orders_status.setText("Error: " + (exc.message if isinstance(exc, ApiError) else "Something went wrong. Please try again."))

    def _orders_loaded(self, generation: int, listing) -> None:
        if generation != self._orders_generation:
            return
        self._orders = {}
        rows = []
        for r in listing.items:
            order = IntelOrder(r.id, r.number, r.supplier, self._selected_supplier[0] if self._selected_supplier else None,
                               r.responsible, None, r.state_label, r.order_date, r.expected_arrival, None, r.amount_total, r.currency,
                               r.last_updated, r.link)
            self._orders[r.id] = order
            rows.append([cell(r.number or "-", data=r.id), cell("No buyer" if r.unassigned else (r.responsible or "-")),
                         cell(business_time(r.order_date, with_time=False), r.order_date or ""),
                         cell(business_time(r.expected_arrival, with_time=False), r.expected_arrival or ""), cell(r.state_label),
                         cell(amount(r.amount_total), float(r.amount_total) if r.amount_total else 0.0, right=True), cell(r.currency or "-")])
        fill_table(self.orders_table, rows)
        self.detail.clear()
        shown = len(listing.items)
        self.orders_status.setText(("No open orders for this supplier." if listing.total == 0 else
                                    f"Showing {shown} of {listing.total:,} open order(s)." + (" Use the full order list for the rest." if listing.total > shown else ""))
                                   + (" Incomplete: the cache is truncated." if listing.truncated else ""))

    def _order_selected(self) -> None:
        rows = self.orders_table.selectionModel().selectedRows()
        if not rows:
            return
        order = self._orders.get(self.orders_table.item(rows[0].row(), 0).data(Qt.UserRole))
        if order is None or self.listing is None:
            return
        prov = {k: "Odoo source" for k in ("number", "supplier", "buyer", "state", "order_date", "expected_arrival", "amount_total", "currency", "last_updated")}
        self.detail.show_order(order, prov, self.listing.unavailable,
                               age_lines=["Ageing and follow-up reasons are calculated in the Expected date passed and Follow-up sections."])


# ---- D. follow-up ---------------------------------------------------------------------------------------------------------------
FOLLOW_HEADERS = ("PO number", "Supplier", "Buyer", "Follow-up reason", "Relevant date", "Age", "Age basis", "State")


def relevant_date(order: IntelOrder) -> tuple[str, str]:
    """(date text, what the date is). The first reason decides which date matters."""
    rule = order.reasons[0].rule if order.reasons else ""
    if rule == "expected_date_passed":
        return order.expected_date or "-", "expected delivery date"
    if rule in ("approval_over_7_days", "rfq_over_14_days", "missing_buyer"):
        return business_time(order.order_date, with_time=False), "order date"
    return "-", "no expected delivery date"


class FollowUpSection(Section):
    TITLE = "Follow-up"

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.listing = None
        self._by_id: dict[int, IntelOrder] = {}
        self.rule_combo, self.supplier_combo, self.buyer_combo = QComboBox(), QComboBox(), QComboBox()
        self.rule_combo.setObjectName("rule_combo")
        self.supplier_combo.setObjectName("supplier_combo")
        self.buyer_combo.setObjectName("buyer_combo")
        self.quick = QLineEdit()
        self.quick.setObjectName("quick_filter")
        self.quick.setPlaceholderText("Filter this page (PO number, supplier, buyer, reason)")
        self.apply_button = QPushButton("Apply filters")
        self.apply_button.setObjectName("apply_button")
        self.clear_button = QPushButton("Clear")
        self.clear_button.setObjectName("clear_button")
        self.summary = plain_label("", object_name="follow_summary")
        self.age_note = plain_label("", object_name="age_note")
        self._reset_rule_combo({})
        self._combo_suppliers(self.supplier_combo)
        self._combo_buyers(self.buyer_combo)
        self.table = make_table(FOLLOW_HEADERS, stretch=1)
        self.detail = OrderDetailPanel(ctx)
        self.apply_button.clicked.connect(self._apply)
        self.clear_button.clicked.connect(self._clear)
        self.quick.textChanged.connect(lambda t: hide_unmatched(self.table, t))
        self.table.itemSelectionChanged.connect(self._selected)
        filters = QHBoxLayout()
        for w in (self.rule_combo, self.supplier_combo, self.buyer_combo, self.apply_button, self.clear_button, self.refresh_button):
            filters.addWidget(w)
        splitter = QSplitter(Qt.Horizontal)
        left = QWidget()
        lay = QVBoxLayout(left)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.quick)
        lay.addWidget(self.table, 1)
        lay.addLayout(self.pager)
        splitter.addWidget(left)
        splitter.addWidget(self.detail)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label("Orders needing follow-up", object_name="section_title", bold=True))
        for w in (self.info, self.warning, self.summary, self.age_note):
            layout.addWidget(w)
        layout.addLayout(filters)
        layout.addWidget(self.progress)
        layout.addWidget(self.status)
        layout.addWidget(splitter, 1)

    def _reset_rule_combo(self, counts: dict) -> None:
        keep = self.rule_combo.currentData()
        self.rule_combo.clear()
        self.rule_combo.addItem("All follow-up reasons", None)
        for rule, label in RULE_LABELS.items():
            self.rule_combo.addItem(f"{label} ({counts[rule]:,})" if rule in counts else label, rule)
        self.rule_combo.setCurrentIndex(max(self.rule_combo.findData(keep), 0) if keep is not None else 0)

    def current_filters(self) -> dict:
        return {"rule": self.rule_combo.currentData(), "supplier_id": self.supplier_combo.currentData(), **self._buyer_filter(self.buyer_combo)}

    def fetch(self):
        return self.ctx.api.list_intelligence_follow_up(link_base=self.ctx.link_base, page=self.page_number, page_size=PAGE_SIZE,
                                                        **self.current_filters())

    def _apply(self) -> None:
        self.page_number = 1
        self.reload()

    def _clear(self) -> None:
        for combo in (self.rule_combo, self.supplier_combo, self.buyer_combo):
            combo.setCurrentIndex(0)
        self.quick.clear()
        self._apply()

    def on_error(self) -> None:
        fill_table(self.table, [])
        self.detail.clear()
        self.summary.setText("")

    def render(self, listing) -> None:
        self.listing = listing
        self._reset_rule_combo(listing.rule_counts)
        self._combo_suppliers(self.supplier_combo)
        self._combo_buyers(self.buyer_combo)
        self.show_meta(listing.meta)
        self.set_pager(listing.page)
        self._by_id = {o.id: o for o in listing.items}
        rows = []
        for o in listing.items:
            first = o.reasons[0]
            more = f" (+{len(o.reasons) - 1} more)" if len(o.reasons) > 1 else ""
            date_text, _ = relevant_date(o)
            days = first.days
            age = "-" if days is None else (f"{days} day(s)" if first.basis == "Calculated" else f"about {days} day(s)")
            basis = "-" if days is None else ("Calculated" if first.basis == "Calculated" else "Estimated from the order date")
            rows.append([cell(o.number or "-", data=o.id), cell(o.supplier or "-"), cell(o.buyer or "No buyer"),
                         cell(RULE_SHORT.get(first.rule, first.rule) + more), cell(date_text, date_text),
                         cell(age, num(days), right=True), cell(basis), cell(o.state_label)])
        fill_table(self.table, rows)
        self.detail.clear()
        hide_unmatched(self.table, self.quick.text())
        c, na = listing.rule_counts, listing.not_assessable
        self.summary.setText(f"{listing.page.total:,} order(s) need attention. By reason: "
                             + "; ".join(f"{RULE_SHORT[r]} {c.get(r, 0):,}" for r in RULE_LABELS)
                             + f". Thresholds: To Approve over {listing.approval_days} days, RFQ over {listing.rfq_days} days. "
                             f"Not assessable (no order date): {na.get('approval_over_7_days', 0)} To Approve, {na.get('rfq_over_14_days', 0)} RFQ. "
                             "Sorting applies to the rows on this page.")
        self.age_note.setText("Ages marked 'estimated' are measured from the order date, not from an approval or RFQ request date. " + listing.age_note)
        if listing.page.total == 0:
            filtered = any(v not in (None, False) for v in self.current_filters().values())
            self.status.setText("No orders match the current filters." if filtered else "No orders need follow-up under the current rules.")

    def _selected(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows or self.listing is None:
            return
        order = self._by_id.get(self.table.item(rows[0].row(), 0).data(Qt.UserRole))
        if order is not None:
            self.detail.show_order(order, self.listing.provenance, self.listing.unavailable, age_lines=age_lines(order))


# ---- the Purchase page ------------------------------------------------------------------------------------------------------------
class PurchaseWorkspace(QWidget):
    """The Purchase page: Overview, Expected date passed, Supplier analysis, Follow-up and the existing All orders view."""

    session_expired = Signal()

    def __init__(self, api: ApiClient, runner: TaskRunner, *, opener: Callable[[str], bool] = default_opener, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = IntelContext(api, runner, opener)
        self.title_label = plain_label("Purchase", object_name="page_title", bold=True)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("purchase_tabs")
        self.overview = OverviewSection(self.ctx)
        self.late = LateSection(self.ctx)
        self.suppliers = SupplierSection(self.ctx)
        self.follow_up = FollowUpSection(self.ctx)
        self.orders_page = PurchaseDashboardPage(api, runner, opener=opener)
        self.sections: list[QWidget] = [self.overview, self.late, self.suppliers, self.follow_up, self.orders_page]
        for widget, title in zip(self.sections, ("Overview", LATE_HEADING, "Supplier analysis", "Follow-up", "All orders")):
            self.tabs.addTab(widget, title)
            widget.session_expired.connect(self.session_expired.emit)
        self.tabs.currentChanged.connect(self._tab_changed)
        layout = QVBoxLayout(self)
        layout.addWidget(self.title_label)
        layout.addWidget(self.tabs, 1)

    def ensure_loaded(self) -> None:
        self._tab_changed(self.tabs.currentIndex())

    def _tab_changed(self, index: int) -> None:
        if 0 <= index < len(self.sections):
            self.sections[index].ensure_loaded()

    def invalidate(self) -> None:
        for s in self.sections:
            s.invalidate()
