"""Delayed Goods Receipts section of Purchase Analytics: incoming receipts whose Delay Count is above 5.

Read-only. The Delay Count is the number the source system stores for each receipt; this section never calculates, estimates or
replaces it from dates, and it never gives a reason for a delay. Summary counts put each receipt in ONE band only (6 to 10, 11 to 15,
16 or more). The list is filtered, sorted and paged by the service (``GET /purchases/receipts``); the detail window reads one receipt
(``GET /purchases/receipts/{id}``) with its products and related purchase order. Remaining quantity is calculated by the service from
ordered and received quantity and is labelled as calculated. A missing value is a dash, never a zero.
"""
from __future__ import annotations

from typing import Callable, Mapping

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDateEdit, QDialog, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.api.purchase_models import LINK_UNAVAILABLE_TEXT, RECEIPT_MODEL, validate_record_link
from desktop.ui.attention_section import DASH, as_of_text, ist_date
from desktop.ui.purchase_detail import OPEN_LABEL, link_item, order_id_at
from desktop.ui.purchase_page import default_opener
from desktop.ui.widgets import EmptyState, KpiCard, LoadingState, Panel, StateBanner, Themed
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]

PAGE_SIZE = 25
ANY_DATE = QDate(2000, 1, 1)
NOT_CONNECTED_TEXT = "This section is not connected to the service."
DELAY_NOTE = ("Delay Count is the number stored in the source system for each receipt. It is not calculated from dates, and no reason for a "
              "delay is given. Only incoming receipts with a Delay Count above 5 are listed, and by default only OPEN receipts (Ready, "
              "Waiting, Waiting Another Operation). Each receipt is counted in one band only.")
SHOW_CLOSED_TEXT = "Show closed receipts"
NOT_RECEIVED_TEXT = "Not received yet"
RECEIPT_HINT = "Click the receipt number to see all its details."
MIN_DELAY_CHOICES = (("Delay Count greater than 5", 5), ("Delay Count greater than 10", 10), ("Delay Count greater than 15", 15))
LEVEL_CHOICES = (("All alert levels", None), ("Delayed (6 to 10)", "delayed"), ("Highly Delayed (11 to 15)", "highly_delayed"),
                 ("Critically Delayed (16 or more)", "critically_delayed"))
OPEN_STATE_CHOICES = (("All open receipts", None), ("Ready", "assigned"), ("Waiting", "confirmed"), ("Waiting Another Operation", "waiting"))
ALL_STATE_CHOICES = (("All receipt states", None), ("Open receipts", "open"), ("Ready", "assigned"), ("Waiting", "confirmed"),
                     ("Waiting Another Operation", "waiting"), ("Draft", "draft"), ("Done (completed)", "done"), ("Cancelled", "cancel"))
GROUP_TEXT = {"open": "", "completed": " (completed)", "cancelled": " (cancelled)", "draft": " (draft)", "other": ""}
TOTAL_TITLE_OPEN = "Total open delayed receipts"
TOTAL_TITLE_OTHER = "Total delayed receipts (selected states)"
SORT_CHOICES = (("Delay Count", "delay_count"), ("Scheduled date", "scheduled_date"), ("Receipt number", "number"), ("Supplier", "supplier"),
                ("Receipt state", "state"), ("Purchase order", "purchase_order"), ("Responsible", "responsible"))
DIRECTION_CHOICES = (("Highest / newest first", "desc"), ("Lowest / oldest first", "asc"))
HEADERS = ("Receipt number", "Delay Count", "Alert level", "Supplier", "Scheduled date (IST)", "Receipt state", "Purchase order", "Responsible")
HEADER_SORT = {0: "number", 1: "delay_count", 3: "supplier", 4: "scheduled_date", 5: "state", 6: "purchase_order", 7: "responsible"}
SORT_HEADER = {v: k for k, v in HEADER_SORT.items()}
LEVEL_STATE = {"delayed": "warning", "highly_delayed": "overdue", "critically_delayed": "overdue"}
CARD_TITLES = {"total": TOTAL_TITLE_OPEN, "delayed": "Delayed receipts (>5)", "highly_delayed": "Highly delayed receipts (>10)",
               "critically_delayed": "Critically delayed receipts (>15)"}
CARD_SUPPORT = {"total": "Open receipts, Delay Count above 5", "delayed": "Delay Count 6 to 10", "highly_delayed": "Delay Count 11 to 15",
                "critically_delayed": "Delay Count 16 or more"}
PO_OPEN_LABEL = "Open purchase order in Odoo"


def fact_text(value) -> str:
    return value if isinstance(value, str) and value else DASH


def delay_text(row) -> str:
    return f"{row.delay_count:,}"


def quantity_text(value: str | None) -> str:
    return DASH if value is None else value


def received_text(product) -> str:
    """A receipt that is not Done shows 'Not received yet' (Odoo's Quantity is only the prepared amount there); unknown stays a dash."""
    if product.received_status == "not_received_yet":
        return NOT_RECEIVED_TEXT
    return quantity_text(product.received)


def _level_colours(tokens: Tokens, level: str) -> tuple[QColor, QColor]:
    soft, strong = ("warning_soft", "warning") if level == "delayed" else ("overdue_soft", "overdue")
    return QColor(str(tokens[soft])), QColor(str(tokens[strong]))


def style_level_cells(items, tokens: Tokens, level: str) -> None:
    """Highlight by band with colour AND the band name in the text next to it, so colour is never the only signal."""
    background, text = _level_colours(tokens, level)
    for item in items:
        item.setBackground(QBrush(background))
        item.setForeground(QBrush(text))


class ReceiptDetailDialog(QDialog):
    """Complete details of one receipt: receipt facts, products, related purchase order and the link to the source system."""

    def __init__(self, tokens: Tokens, api, runner, receipt_id: int, parent=None, *, opener: Callable[[str], bool] = default_opener):
        super().__init__(parent)
        self.tokens = tokens
        self._api, self._runner, self._opener = api, runner, opener
        self.receipt_id = receipt_id
        self.detail = None
        self.loaded = False
        self.expired = False
        self._closed = False
        self.values: dict[str, QLabel] = {}
        self.order_values: dict[str, QLabel] = {}
        self.setObjectName("receipt_detail_dialog")
        self.setWindowTitle("Goods receipt details")
        self.setModal(False)
        self.resize(760, 760)
        col = QVBoxLayout(self)
        col.setSpacing(10)
        self.title_label = QLabel("Loading receipt…")
        self.title_label.setObjectName("receipt_dialog_title")
        self.title_label.setTextFormat(Qt.PlainText)
        self.title_label.setWordWrap(True)
        col.addWidget(self.title_label)
        self.loading_state = LoadingState("Loading receipt…", tokens)
        col.addWidget(self.loading_state)
        self.message = QLabel("")
        self.message.setObjectName("receipt_dialog_message")
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        self.message.hide()
        col.addWidget(self.message)
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(16)
        self.grid.setVerticalSpacing(5)
        col.addLayout(self.grid)
        self.products_heading = QLabel("Products")
        self.products_heading.hide()
        col.addWidget(self.products_heading)
        self.products_table = QTableWidget(0, 5)
        self.products_table.setObjectName("receipt_products_table")
        self.products_table.setAccessibleName("Products of the receipt")
        self.products_table.setHorizontalHeaderLabels(("Product", "Ordered quantity", "Received quantity", "Remaining quantity (calculated)", "Unit of measure"))
        self.products_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.products_table.verticalHeader().setVisible(False)
        self.products_table.horizontalHeader().setStretchLastSection(True)
        self.products_table.setMinimumHeight(120)
        self.products_table.hide()
        col.addWidget(self.products_table)
        self.order_heading = QLabel("Related purchase order")
        self.order_heading.hide()
        col.addWidget(self.order_heading)
        self.order_grid = QGridLayout()
        self.order_grid.setHorizontalSpacing(16)
        self.order_grid.setVerticalSpacing(5)
        col.addLayout(self.order_grid)
        self.order_note = QLabel("")
        self.order_note.setObjectName("receipt_order_note")
        self.order_note.setTextFormat(Qt.PlainText)
        self.order_note.setWordWrap(True)
        self.order_note.hide()
        col.addWidget(self.order_note)
        self.notes_box = QVBoxLayout()
        col.addLayout(self.notes_box)
        buttons = QHBoxLayout()
        self.open_button = QPushButton(OPEN_LABEL)
        self.open_button.setObjectName("receipt_dialog_open")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self.open_in_source)
        self.open_order_button = QPushButton(PO_OPEN_LABEL)
        self.open_order_button.setObjectName("receipt_dialog_open_order")
        self.open_order_button.setEnabled(False)
        self.open_order_button.hide()
        self.open_order_button.clicked.connect(self.open_order_in_source)
        self.close_button = QPushButton("Close")
        self.close_button.clicked.connect(self.close)
        buttons.addWidget(self.open_button)
        buttons.addWidget(self.open_order_button)
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)
        col.addLayout(buttons)
        self.link_label = QLabel("")
        self.link_label.setObjectName("receipt_dialog_link_note")
        self.link_label.setTextFormat(Qt.PlainText)
        self.link_label.setWordWrap(True)
        col.addWidget(self.link_label)
        col.addStretch(1)
        self._style()
        self.loading_state.start()
        self._load()

    # ---- loading -----------------------------------------------------------------------------------------------------------------
    def _load(self) -> None:
        api, rid = self._api, self.receipt_id
        self._runner.submit(lambda: api.get_receipt(rid), self._ok, self._failed)

    @staticmethod
    def _fill(grid: QGridLayout, store: dict, facts) -> None:
        for i, (caption, value) in enumerate(facts):
            cap, val = QLabel(caption + ":"), QLabel(value)
            for lab in (cap, val):
                lab.setTextFormat(Qt.PlainText)
                lab.setWordWrap(True)
            grid.addWidget(cap, i, 0, Qt.AlignTop)
            grid.addWidget(val, i, 1)
            store[caption] = val

    def _ok(self, detail) -> None:
        if self._closed:
            return
        self.detail, self.loaded = detail, True
        r = detail.receipt
        self.loading_state.stop()
        self.loading_state.hide()
        self.message.hide()
        self.title_label.setText(f"Goods receipt {r.number or 'without a number'}")
        self._fill(self.grid, self.values, (
            ("Receipt number", fact_text(r.number)), ("Delay Count", f"{r.delay_count:,}  ({r.alert_label}; the number stored in the source system)"),
            ("Receipt state", r.state_label + GROUP_TEXT.get(r.state_group, "")), ("Scheduled date (IST)", ist_date(r.scheduled_date)),
            ("Completion date (IST)", ist_date(r.date_done)), ("Creation date (IST)", ist_date(r.created)),
            ("Origin / source document", fact_text(r.origin)), ("Picking type", fact_text(r.picking_type)),
            ("Supplier", r.supplier or "No supplier"), ("Destination", fact_text(r.destination)),
            ("Responsible user", r.responsible or "Not assigned"), ("Record number", str(r.id))))
        self.products_heading.show()
        self.products_table.show()
        self.products_table.setRowCount(len(detail.products))
        for ri, p in enumerate(detail.products):
            cells = (p.product or "No product", quantity_text(p.ordered), received_text(p), quantity_text(p.remaining), p.unit or "No unit")
            for ci, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                if ci in (1, 2, 3):
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.products_table.setItem(ri, ci, item)
        if not detail.products:
            self.products_heading.setText("Products: none are cached for this receipt")
        self.order_heading.show()
        po = detail.purchase_order
        if po is not None:
            self._fill(self.order_grid, self.order_values, (
                ("Purchase order", fact_text(po.number)), ("Supplier", po.supplier or "No supplier"), ("Buyer", po.buyer or "Not assigned"),
                ("State", po.state_label), ("Order date (IST)", ist_date(po.order_date))))
            self.open_order_button.show()
            self.open_order_button.setEnabled(po.link is not None)
        if detail.purchase_order_note:
            self.order_note.setText(detail.purchase_order_note)
            self.order_note.show()
        for text in detail.notes:
            line = QLabel(text)
            line.setTextFormat(Qt.PlainText)
            line.setWordWrap(True)
            self.notes_box.addWidget(line)
        usable = r.link is not None
        self.open_button.setEnabled(usable)
        self.link_label.setText("" if usable else (detail.link.message or LINK_UNAVAILABLE_TEXT))
        self._style()

    def _failed(self, exc: BaseException) -> None:
        if self._closed:
            return
        self.loading_state.stop()
        self.loading_state.hide()
        if isinstance(exc, SessionExpired):
            self.expired = True
            self.message.setText("Your session has ended. Sign in again to see this receipt.")
            signal = getattr(self.parent(), "session_expired", None)
            if signal is not None:
                signal.emit()
        else:
            self.message.setText("This receipt could not be opened: " + (exc.message if isinstance(exc, ApiError) else "Something went wrong."))
        self.title_label.setText("Goods receipt")
        self.message.show()

    # ---- the links ---------------------------------------------------------------------------------------------------------------
    def open_in_source(self) -> bool:
        d = self.detail
        if d is None or d.receipt.link is None:
            return False
        checked = validate_record_link(d.receipt.link, d.receipt.id, d.link.base, RECEIPT_MODEL)
        if checked is None:
            self.link_label.setText("The link was not opened: " + LINK_UNAVAILABLE_TEXT)
            return False
        return bool(self._opener(checked))

    def open_order_in_source(self) -> bool:
        d = self.detail
        po = d.purchase_order if d else None
        if po is None or po.link is None:
            return False
        checked = validate_record_link(po.link, po.id, d.link.base)
        if checked is None:
            self.link_label.setText("The link was not opened: " + LINK_UNAVAILABLE_TEXT)
            return False
        return bool(self._opener(checked))

    def done(self, result: int) -> None:
        self._closed = True
        self.loading_state.stop()
        super().done(result)

    def _style(self) -> None:
        t = self.tokens
        self.setStyleSheet(f"QDialog#receipt_detail_dialog {{ background: {t['surface']}; }} QLabel {{ color: {t['text']}; "
                           f"font-size: {t['font_body']}pt; background: transparent; }}")
        self.message.setStyleSheet(f"color: {t['overdue']}; font-size: {t['font_body']}pt; background: transparent;")
        self.link_label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;")


def show_receipt_detail(owner, receipt_id: int, *, opener: Callable[[str], bool] | None = None) -> ReceiptDetailDialog | None:
    """Open (and keep a reference to) the detail window for ``receipt_id``. ``owner`` provides ``tokens``, ``_api`` and ``_runner``."""
    if getattr(owner, "_api", None) is None or getattr(owner, "_runner", None) is None or type(receipt_id) is not int or receipt_id < 1:
        return None
    previous = getattr(owner, "detail_dialog", None)
    if previous is not None:
        previous.close()
    kwargs = {"opener": opener} if opener is not None else {}
    dialog = ReceiptDetailDialog(owner.tokens, owner._api, owner._runner, receipt_id, owner, **kwargs)
    owner.detail_dialog = dialog
    dialog.show()
    return dialog


class DelayedReceiptsSection(QWidget, Themed):
    session_expired = Signal()

    def __init__(self, tokens: Tokens, api: ApiClient | None = None, runner: TaskRunner | None = None, parent: QWidget | None = None,
                 *, opener: Callable[[str], bool] = default_opener):
        super().__init__(parent)
        self._init_theme(tokens)
        self._api, self._runner, self._opener = api, runner, opener
        self.setObjectName("delayed_receipts_section")
        self.setAccessibleName("Delayed goods receipts")
        self.loaded = False
        self.loading = False
        self.requests_started = 0
        self.page = 1
        self.pages = 1
        self.total = 0
        self.rows: tuple = ()
        self.summary = None
        self.detail_dialog = None
        self._has_list = False
        self._pending = 0
        self._list_generation = self._options_generation = self._summary_generation = 0

        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(16)
        top = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setObjectName("receipts_status")
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setWordWrap(True)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setAccessibleName("Refresh delayed receipts")
        self.refresh_button.clicked.connect(self.reload)
        top.addWidget(self.status_label, 1)
        top.addWidget(self.refresh_button, 0, Qt.AlignTop)
        col.addLayout(top)
        self.banners = QVBoxLayout()
        self.banners.setSpacing(8)
        col.addLayout(self.banners)
        self.note = StateBanner("info", DELAY_NOTE, tokens)
        col.addWidget(self.note)

        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.cards: dict[str, KpiCard] = {}
        for key in ("total", "delayed", "highly_delayed", "critically_delayed"):
            card = KpiCard(CARD_TITLES[key], DASH, tokens, CARD_SUPPORT[key], state=LEVEL_STATE.get(key), interactive=key != "total")
            card.setObjectName("receipts_card_" + key)
            if key != "total":
                card.clicked.connect(lambda k=key: self.filter_level(k))
            self.cards[key] = card
            cards.addWidget(card)
        col.addLayout(cards)
        self.closed_hint = QLabel("")
        self.closed_hint.setObjectName("receipts_closed_hint")
        self.closed_hint.setTextFormat(Qt.PlainText)
        self.closed_hint.setWordWrap(True)
        col.addWidget(self.closed_hint)

        self.filter_panel = Panel("Search and filter", tokens, None)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("receipts_search")
        self.search_edit.setMaxLength(64)
        self.search_edit.setPlaceholderText("Receipt number or source document")
        self.search_edit.setAccessibleName("Search receipts")
        self.purchase_edit = QLineEdit()
        self.purchase_edit.setObjectName("receipts_purchase_filter")
        self.purchase_edit.setMaxLength(64)
        self.purchase_edit.setPlaceholderText("Purchase order number")
        self.purchase_edit.setAccessibleName("Filter by purchase order")
        self.delay_combo = self._combo("receipts_delay_filter", "Filter by Delay Count", MIN_DELAY_CHOICES)
        self.level_combo = self._combo("receipts_level_filter", "Filter by alert level", LEVEL_CHOICES)
        self.state_combo = self._combo("receipts_state_filter", "Filter by receipt state", OPEN_STATE_CHOICES)
        self.show_closed = QCheckBox(SHOW_CLOSED_TEXT)
        self.show_closed.setObjectName("receipts_show_closed")
        self.show_closed.setAccessibleName("Show closed receipts")
        self.show_closed.setToolTip("Off: only open receipts. On: also Done, Cancelled and Draft receipts; the cards are recalculated.")
        self.show_closed.toggled.connect(self._view_changed)
        self.supplier_combo = self._combo("receipts_supplier_filter", "Filter by supplier", (("All suppliers", None),))
        self.date_from = self._date_edit("receipts_date_from", "Scheduled from")
        self.date_to = self._date_edit("receipts_date_to", "Scheduled to")
        self.sort_combo = self._combo("receipts_sort", "Sort by", SORT_CHOICES)
        self.direction_combo = self._combo("receipts_direction", "Sort direction", DIRECTION_CHOICES)
        for r, items in enumerate(((("Delay Count", self.delay_combo), ("Alert level", self.level_combo)),
                                   (("Receipt state", self.state_combo), ("Supplier", self.supplier_combo)),
                                   (("Scheduled from", self.date_from), ("Scheduled to", self.date_to)),
                                   (("Purchase order", self.purchase_edit), ("Search", self.search_edit)),
                                   (("Sort by", self.sort_combo), ("Direction", self.direction_combo)))):
            c = 0
            for caption, widget in items:
                label = QLabel(caption + ":")
                label.setTextFormat(Qt.PlainText)
                grid.addWidget(label, r, c)
                grid.addWidget(widget, r, c + 1)
                c += 2
        self.filter_panel.body.addLayout(grid)
        self.filter_panel.body.addWidget(self.show_closed)
        buttons = QHBoxLayout()
        self.apply_button = QPushButton("Apply")
        self.clear_button = QPushButton("Clear filters")
        self.filter_message = QLabel("")
        self.filter_message.setObjectName("receipts_filter_message")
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
        self.purchase_edit.returnPressed.connect(self.apply_filters)
        col.addWidget(self.filter_panel)

        self.list_panel = Panel("Delayed goods receipts", tokens, "Filtering, sorting and paging are done by the service on the cached data. "
                                "Click a column heading to sort by it, or a receipt number to open its details.")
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
        self.loading_state = LoadingState("Loading receipts…", tokens)
        self.loading_state.hide()
        self.list_panel.body.addWidget(self.loading_state)
        self.list_message = QLabel("")
        self.list_message.setObjectName("receipts_list_message")
        self.list_message.setTextFormat(Qt.PlainText)
        self.list_message.setWordWrap(True)
        self.list_message.hide()
        self.list_panel.body.addWidget(self.list_message)
        self.table = QTableWidget(0, len(HEADERS))
        self.table.setObjectName("receipts_table")
        self.table.setAccessibleName("Delayed goods receipts")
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
        header.setSortIndicator(SORT_HEADER["delay_count"], Qt.DescendingOrder)
        for i in range(len(HEADERS) - 1):
            header.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        header.sectionClicked.connect(self._header_clicked)
        self.table.cellClicked.connect(self._receipt_clicked)
        self.list_panel.body.addWidget(self.table)
        self.empty_state = EmptyState("No delayed receipts", "", tokens)
        self.empty_state.hide()
        self.list_panel.body.addWidget(self.empty_state)
        col.addWidget(self.list_panel)

        self._set_paging()
        self._restyle()
        if api is None or runner is None:
            self.status_label.setText(NOT_CONNECTED_TEXT)
            self.refresh_button.setEnabled(False)
            self.apply_button.setEnabled(False)

    # ---- construction helpers --------------------------------------------------------------------------------------------------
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

    # ---- page interface --------------------------------------------------------------------------------------------------------
    @property
    def connected(self) -> bool:
        return self._api is not None and self._runner is not None

    def ensure_loaded(self) -> None:
        if self.connected and not self.loaded and not self.loading and self.requests_started == 0:
            self.reload()

    def invalidate(self) -> None:
        self._list_generation += 1
        self._options_generation += 1
        self._summary_generation += 1
        self.loading = False
        self._pending = 0
        self.loading_state.stop()
        self.loading_state.hide()
        if self.connected:
            self.refresh_button.setEnabled(True)

    # ---- filters ---------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _date_text(edit: QDateEdit) -> str | None:
        return None if edit.date() <= ANY_DATE else edit.date().toString("yyyy-MM-dd")

    def current_filters(self) -> dict:
        return {"view": self.view, "min_delay": self.delay_combo.currentData(), "level": self.level_combo.currentData(), "state": self.state_combo.currentData(),
                "supplier_id": self.supplier_combo.currentData(), "scheduled_from": self._date_text(self.date_from),
                "scheduled_to": self._date_text(self.date_to), "purchase_order": self.purchase_edit.text().strip() or None,
                "search": self.search_edit.text().strip() or None, "sort": self.sort_combo.currentData(),
                "direction": self.direction_combo.currentData()}

    @property
    def view(self) -> str:
        return "all" if self.show_closed.isChecked() else "open"

    def _rebuild_states(self) -> None:
        """Closed states exist in the state filter only while the switch is on; the choice goes back to 'all' of them."""
        self.state_combo.blockSignals(True)
        self.state_combo.clear()
        for label, data in (ALL_STATE_CHOICES if self.show_closed.isChecked() else OPEN_STATE_CHOICES):
            self.state_combo.addItem(label, data)
        self.state_combo.setCurrentIndex(0)
        self.state_combo.blockSignals(False)

    def _view_changed(self, _checked: bool = False) -> None:
        self._rebuild_states()
        if self.connected:
            self.apply_filters()
        else:
            self._update_titles()

    def set_show_closed(self, on: bool, reload: bool = True) -> None:
        self.show_closed.blockSignals(True)
        self.show_closed.setChecked(on)
        self.show_closed.blockSignals(False)
        self._rebuild_states()
        if reload and self.connected:
            self.apply_filters()
        else:
            self._update_titles()

    def apply_filters(self) -> None:
        f = self.current_filters()
        if f["scheduled_from"] and f["scheduled_to"] and f["scheduled_from"] > f["scheduled_to"]:
            self.filter_message.setText("The 'Scheduled from' date is after the 'Scheduled to' date. Nothing was changed.")
            self.filter_message.show()
            return
        self.filter_message.hide()
        self.page = 1
        self._sync_indicator()
        self._load_list()
        self._request_summary()

    def clear_filters(self) -> None:
        self.search_edit.clear()
        self.purchase_edit.clear()
        if self.show_closed.isChecked():
            self.set_show_closed(False, reload=False)
        for combo in (self.delay_combo, self.level_combo, self.state_combo, self.supplier_combo, self.sort_combo, self.direction_combo):
            combo.setCurrentIndex(0)
        self.date_from.setDate(ANY_DATE)
        self.date_to.setDate(ANY_DATE)
        self.apply_filters()

    def filter_level(self, level: str) -> None:
        """A summary card was clicked: show only that band."""
        self.level_combo.setCurrentIndex(max(0, self.level_combo.findData(level)))
        self.delay_combo.setCurrentIndex(0)
        self.apply_filters()

    def _sync_indicator(self) -> None:
        self.table.horizontalHeader().setSortIndicator(
            SORT_HEADER[self.sort_combo.currentData()], Qt.DescendingOrder if self.direction_combo.currentData() == "desc" else Qt.AscendingOrder)

    def _header_clicked(self, index: int) -> None:
        field = HEADER_SORT.get(index)
        if field is None:
            return
        if self.sort_combo.currentData() == field:
            self.direction_combo.setCurrentIndex(1 - self.direction_combo.currentIndex())
        else:
            self.sort_combo.setCurrentIndex(self.sort_combo.findData(field))
            self.direction_combo.setCurrentIndex(1 if field in ("number", "supplier", "state", "purchase_order", "responsible") else 0)
        self.apply_filters()

    # ---- loading -----------------------------------------------------------------------------------------------------------------
    def reload(self) -> None:
        if not self.connected:
            return
        self._options_generation += 1
        self._summary_generation += 1
        og, sg = self._options_generation, self._summary_generation
        self._pending = 3
        self.loading = True
        self.requests_started += 1
        self.refresh_button.setEnabled(False)
        self.status_label.setText("Loading…")
        self._runner.submit(self._api.get_receipt_options, lambda data: self._options_ok(og, data), lambda exc: self._side_failed(og, "options", exc))
        self._runner.submit(lambda: self._api.get_receipt_summary(view=self.view, state=self.state_combo.currentData()),
                            lambda data: self._summary_ok(sg, data), lambda exc: self._side_failed(sg, "summary", exc))
        self._request_list()

    def _request_summary(self) -> None:
        """Recalculate the cards for the selected view and state (used when a filter changes; the first load counts it in ``_pending``)."""
        if not self.connected:
            return
        self._summary_generation += 1
        generation, view, state = self._summary_generation, self.view, self.state_combo.currentData()
        self._runner.submit(lambda: self._api.get_receipt_summary(view=view, state=state), lambda data: self._summary_ok(generation, data, True),
                            lambda exc: self._side_failed(generation, "summary", exc, True))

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
        self._runner.submit(lambda: self._api.list_receipts(page=page, page_size=PAGE_SIZE, **f),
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
        keep = self.supplier_combo.currentData()
        self.supplier_combo.blockSignals(True)
        self.supplier_combo.clear()
        self.supplier_combo.addItem("All suppliers", None)
        for supplier_id, name in options.suppliers:
            self.supplier_combo.addItem(name, supplier_id)
        self.supplier_combo.setCurrentIndex(max(self.supplier_combo.findData(keep) if keep is not None else 0, 0))
        self.supplier_combo.blockSignals(False)
        self._settle()

    def _update_titles(self, summary=None) -> None:
        open_only = (summary.view == "open" and summary.state in (None, "open", "assigned", "confirmed", "waiting")) if summary else \
            (self.view == "open")
        self.cards["total"].title_label.setText(TOTAL_TITLE_OPEN if open_only else TOTAL_TITLE_OTHER)
        self.cards["total"].supporting_label.setText("Open receipts, Delay Count above 5" if open_only else "Selected states, Delay Count above 5")
        if summary is None:
            return
        g = summary.all_groups
        hidden = [f"{g['completed']:,} completed", f"{g['cancelled']:,} cancelled", f"{g['draft']:,} draft"]
        if summary.view == "open" and summary.state is None:
            self.closed_hint.setText("Hidden in this view: " + ", ".join(hidden) + " delayed receipts. Turn on \"" + SHOW_CLOSED_TEXT + "\" to see them.")
        else:
            self.closed_hint.setText("All delayed receipts by group: " + f"{g['open']:,} open, " + ", ".join(hidden) + ".")

    def _summary_ok(self, generation: int, summary, standalone: bool = False) -> None:
        if generation != self._summary_generation:
            return
        self.summary = summary
        self._update_titles(summary)
        self.cards["total"].set_value(f"{summary.total:,}")
        for key in ("delayed", "highly_delayed", "critically_delayed"):
            self.cards[key].set_value(f"{getattr(summary, key):,}")
        if not standalone:
            self._settle()

    def _side_failed(self, generation: int, kind: str, exc: BaseException, standalone: bool = False) -> None:
        current = self._options_generation if kind == "options" else self._summary_generation
        if generation != current:
            return
        if not standalone:
            self._settle()
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
        # without the supplier list the filter stays at "All"; without the summary the cards keep their dashes. The list is unaffected.

    def _list_ok(self, generation: int, data) -> None:
        if generation != self._list_generation:
            return
        self.loading_state.stop()
        self.loading_state.hide()
        self.rows = data.items
        self._has_list = True
        self.total, self.pages = data.total, max(1, data.pages)
        self.page = min(max(1, data.page), self.pages)
        self._clear_banners()
        meta = data.meta
        if not meta.complete:
            for reason in meta.incomplete_reasons:
                self.banners.addWidget(StateBanner("partial", reason, self.tokens))
        self.list_message.hide()
        self._fill_table()
        if not data.items:
            self.empty_state.title_label.setText("No delayed receipts to show")
            self.empty_state.text_label.setText("No cached receipt matches the filters." if self._filtered()
                                                else ("No open incoming receipt in the cached data has a Delay Count above 5. Turn on \"" + SHOW_CLOSED_TEXT
                                                      + "\" to include completed and cancelled ones.") if self.view == "open"
                                                else "No incoming receipt in the cached data has a Delay Count above 5.")
            self.empty_state.show()
            self.table.hide()
        else:
            self.empty_state.hide()
            self.table.show()
        self._set_paging()
        self._settle()
        self.status_label.setText((f"{self.total:,} receipt(s) match. " if self._filtered() else f"{self.total:,} delayed receipt(s). ")
                                  + as_of_text(meta.as_of))

    def _filtered(self) -> bool:
        f = self.current_filters()
        return (any(f[k] for k in ("level", "state", "supplier_id", "scheduled_from", "scheduled_to", "purchase_order", "search"))
                or f["min_delay"] != 5 or f["view"] != "open")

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
        t = self.table
        t.blockSignals(True)
        t.setRowCount(len(self.rows))
        for r, o in enumerate(self.rows):
            t.setItem(r, 0, link_item(o.number or "No number", o.id, self.tokens))
            cells = [delay_text(o), o.alert_label, o.supplier or "No supplier", ist_date(o.scheduled_date), o.state_label + GROUP_TEXT.get(o.state_group, ""),
                     o.purchase_order or "No purchase order", o.responsible or "Not assigned"]
            for ci, text in enumerate(cells, start=1):
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                if ci == 1:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if ci in (1, 2):
                    style_level_cells((item,), self.tokens, o.alert_level)
                if ci == 5 and o.state_group != "open":
                    item.setForeground(QBrush(QColor(str(self.tokens["text_secondary"]))))          # closed receipts read as not actionable
                t.setItem(r, ci, item)
        t.resizeRowsToContents()
        t.blockSignals(False)

    def _receipt_clicked(self, row: int, column: int) -> None:
        if column != 0:
            return
        receipt_id = order_id_at(self.table, row)
        if receipt_id is not None:
            show_receipt_detail(self, receipt_id, opener=self._opener)

    # ---- paging ------------------------------------------------------------------------------------------------------------------
    def _go(self, page: int) -> None:
        if 1 <= page <= self.pages and page != self.page and self.connected:
            self.page = page
            self._request_list()

    def _set_paging(self, busy: bool = False) -> None:
        self.page_label.setText(f"Page {self.page:,} of {self.pages:,}  |  {self.total:,} receipt(s)" if self._has_list else DASH)
        self.prev_button.setEnabled(not busy and self.page > 1)
        self.next_button.setEnabled(not busy and self.page < self.pages)

    # ---- helpers -----------------------------------------------------------------------------------------------------------------
    def _clear_banners(self) -> None:
        while self.banners.count():
            item = self.banners.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    @staticmethod
    def _error_text(exc: BaseException) -> str:
        return exc.message if isinstance(exc, ApiError) else "Something went wrong."

    def _restyle(self) -> None:
        t = self.tokens
        body = f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;"
        for label in (self.status_label, self.page_label):
            label.setStyleSheet(body)
        for label in (self.list_message, self.filter_message):
            label.setStyleSheet(f"color: {t['overdue']}; font-size: {t['font_body']}pt; background: transparent;")
