"""Purchase order detail window (Stage 7C) and the schedule / age helpers shared by the purchase tables.

Opened by clicking a PO number in any Purchase table. Read-only: one summary read (for the configured web address) and one order read.
It shows everything the approved data holds for the order and names what it does NOT hold (created date, order lines, receipts and
received quantities), instead of leaving it out silently or inventing it. The link to the source system is built by the service from the
configured web address and the record id, then checked again here; it is never built from the order number.

Schedule status is calculated only from the expected date and the business date (Asia/Kolkata), and only for confirmed open orders. It
never says an order is received, late or unreceived: receipt data is not available, so a passed date says exactly that.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Callable, Mapping

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import QDialog, QGridLayout, QHBoxLayout, QLabel, QPushButton, QTableWidgetItem, QVBoxLayout

from desktop.api.errors import ApiError, SessionExpired
from desktop.api.purchase_models import LINK_UNAVAILABLE_TEXT, validate_record_link
from desktop.ui.attention_section import DASH, ist_date
from desktop.ui.purchase_page import default_opener
from desktop.ui.supplier_section import amount_text
from desktop.ui.widgets import LoadingState, StateBanner

Tokens = Mapping[str, object]

IST = timezone(timedelta(hours=5, minutes=30))
APPROACHING_DAYS = 3
UNAVAILABLE = (("Created date", "not in the approved data; the order date shown is the date recorded on the order"),
               ("Order lines", "not in the approved data"),
               ("Receipts and received quantities", "not in the approved data, so receipt progress cannot be shown"),
               ("Receipt status", "not in the approved data; an order is never shown as received or unreceived from its state"))
OPEN_LABEL = "Open in Odoo"
NO_LINK_TEXT = "No link: the web address of the source system is not configured, or the link could not be verified."
PO_HINT = "Click the order number to see all its details."


def business_today() -> date:
    return datetime.now(IST).date()


def _expected(row) -> date | None:
    text = ist_date(row.expected_arrival)
    try:
        return None if text == DASH else date.fromisoformat(text)
    except ValueError:
        return None


def days_to_expected(row, today: date) -> int | None:
    """Whole days from today to the expected date (negative = passed), or None when there is none."""
    planned = _expected(row)
    return None if planned is None else (planned - today).days


def order_age_days(row, today: date) -> int | None:
    """Whole days since the ORDER date (not a delivery delay). None when the order has no readable date or it lies in the future."""
    text = ist_date(row.order_date)
    try:
        days = (today - date.fromisoformat(text)).days if text != DASH else None
    except ValueError:
        return None
    return days if days is not None and days >= 0 else None


def schedule_status(row, today: date) -> str:
    """One plain sentence: where the expected date stands. Only confirmed open orders have a delivery schedule."""
    if not row.is_open:
        return "Closed order"
    if row.group != "confirmed":
        return "Not confirmed yet, so no delivery schedule"
    ahead = days_to_expected(row, today)
    if ahead is None:
        return "No scheduled date"
    if ahead < 0:
        return f"Scheduled date passed {-ahead:,} day(s) ago, receipt status unavailable"
    if ahead == 0:
        return "Approaching: scheduled for today"
    if ahead <= APPROACHING_DAYS:
        return f"Approaching: {ahead:,} day(s) remaining"
    return f"Scheduled: {ahead:,} day(s) remaining"


def schedule_short(row, today: date) -> str:
    """The same status for a table column."""
    if not row.is_open:
        return "Closed"
    if row.group != "confirmed":
        return DASH
    ahead = days_to_expected(row, today)
    if ahead is None:
        return "No scheduled date"
    if ahead < 0:
        return f"Date passed ({-ahead:,} d ago)"
    if ahead <= APPROACHING_DAYS:
        return "Approaching" + (" (today)" if ahead == 0 else f" ({ahead:,} d)")
    return f"Scheduled ({ahead:,} d)"


# ---- clickable PO numbers ---------------------------------------------------------------------------------------------------------
def link_item(text: str, order_id: int, tokens: Tokens) -> QTableWidgetItem:
    """A table cell that looks and behaves like a link: underlined, in the accent colour, carrying the record id."""
    item = QTableWidgetItem(text)
    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
    font = QFont(item.font())
    font.setUnderline(True)
    item.setFont(font)
    item.setForeground(QBrush(QColor(str(tokens["accent"]))))
    item.setData(Qt.UserRole, int(order_id))
    item.setToolTip(PO_HINT)
    return item


def order_id_at(table, row: int, column: int = 0) -> int | None:
    item = table.item(row, column)
    value = item.data(Qt.UserRole) if item is not None else None
    return value if type(value) is int and value > 0 else None


class PurchaseDetailDialog(QDialog):
    def __init__(self, tokens: Tokens, api, runner, order_id: int, parent=None, *, today_fn: Callable[[], date] = business_today,
                 opener: Callable[[str], bool] = default_opener):
        super().__init__(parent)
        self.tokens = tokens
        self._api, self._runner, self._today_fn, self._opener = api, runner, today_fn, opener
        self.order_id = order_id
        self.row = None
        self.link_message: str | None = None
        self.link_base: str | None = None
        self._closed = False
        self.loaded = False
        self.expired = False
        self.setObjectName("purchase_detail_dialog")
        self.setWindowTitle("Purchase order details")
        self.setModal(False)
        self.resize(640, 640)
        col = QVBoxLayout(self)
        col.setSpacing(12)
        self.title_label = QLabel("Loading purchase order…")
        self.title_label.setObjectName("detail_dialog_title")
        self.title_label.setTextFormat(Qt.PlainText)
        self.title_label.setWordWrap(True)
        col.addWidget(self.title_label)
        self.loading_state = LoadingState("Loading order…", tokens)
        col.addWidget(self.loading_state)
        self.message = QLabel("")
        self.message.setObjectName("detail_dialog_message")
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        self.message.hide()
        col.addWidget(self.message)
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(16)
        self.grid.setVerticalSpacing(6)
        col.addLayout(self.grid)
        self.values: dict[str, QLabel] = {}
        self.unavailable_box = QVBoxLayout()
        col.addLayout(self.unavailable_box)
        buttons = QHBoxLayout()
        self.open_button = QPushButton(OPEN_LABEL)
        self.open_button.setObjectName("detail_dialog_open")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self.open_in_source)
        self.close_button = QPushButton("Close")
        self.close_button.clicked.connect(self.close)
        buttons.addWidget(self.open_button)
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)
        col.addLayout(buttons)
        self.link_label = QLabel("")
        self.link_label.setObjectName("detail_dialog_link_note")
        self.link_label.setTextFormat(Qt.PlainText)
        self.link_label.setWordWrap(True)
        col.addWidget(self.link_label)
        col.addStretch(1)
        self._style()
        self.loading_state.start()
        self._load()

    # ---- loading ---------------------------------------------------------------------------------------------------------------
    def _load(self) -> None:
        api, order_id = self._api, self.order_id

        def fetch():
            link = api.get_purchase_summary().link
            return api.get_purchase(order_id, link_base=link.base), link
        self._runner.submit(fetch, self._ok, self._failed)

    def _ok(self, result) -> None:
        if self._closed:
            return
        row, link = result
        self.row, self.link_base, self.link_message = row, link.base, link.message
        self.loaded = True
        self.loading_state.stop()
        self.loading_state.hide()
        self.message.hide()
        today = self._today_fn()
        age = order_age_days(row, today)
        self.title_label.setText(f"Purchase order {row.number or 'without a number'}")
        facts = (("Supplier", row.supplier or "No supplier"), ("Responsible buyer", row.responsible or "Not assigned"),
                 ("Status", row.state_label), ("Order date (IST)", ist_date(row.order_date)),
                 ("Order age", DASH if age is None else f"{age:,} day(s) since the order date (this is age, not a delivery delay)"),
                 ("Scheduled / expected date (IST)", ist_date(row.expected_arrival)),
                 ("Schedule status", schedule_status(row, today)), ("Amount", amount_text(row)),
                 ("Last updated (IST)", ist_date(row.last_updated)), ("Open order", "Yes" if row.is_open else "No"),
                 ("Record number", str(row.id)))
        for i, (caption, value) in enumerate(facts):
            cap, val = QLabel(caption + ":"), QLabel(value)
            for lab in (cap, val):
                lab.setTextFormat(Qt.PlainText)
                lab.setWordWrap(True)
            self.grid.addWidget(cap, i, 0, Qt.AlignTop)
            self.grid.addWidget(val, i, 1)
            self.values[caption] = val
        heading = QLabel("Not available in the approved data")
        heading.setTextFormat(Qt.PlainText)
        self.unavailable_box.addWidget(heading)
        for name, why in UNAVAILABLE:
            line = QLabel(f"{name}: {why}.")
            line.setTextFormat(Qt.PlainText)
            line.setWordWrap(True)
            self.unavailable_box.addWidget(line)
        usable = row.link is not None
        self.open_button.setEnabled(usable)
        self.link_label.setText("" if usable else (link.message or NO_LINK_TEXT))
        self._style()

    def _failed(self, exc: BaseException) -> None:
        if self._closed:
            return
        self.loading_state.stop()
        self.loading_state.hide()
        if isinstance(exc, SessionExpired):
            self.expired = True
            self.message.setText("Your session has ended. Sign in again to see this order.")
            signal = getattr(self.parent(), "session_expired", None)
            if signal is not None:
                signal.emit()
        else:
            text = exc.message if isinstance(exc, ApiError) else "Something went wrong."
            self.message.setText(f"This order could not be opened: {text}")
        self.title_label.setText("Purchase order")
        self.message.show()

    # ---- the link --------------------------------------------------------------------------------------------------------------
    def open_in_source(self) -> bool:
        row = self.row
        if row is None or row.link is None:
            return False
        checked = validate_record_link(row.link, row.id, self.link_base)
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
        self.setStyleSheet(f"QDialog#purchase_detail_dialog {{ background: {t['surface']}; }} QLabel {{ color: {t['text']}; "
                           f"font-size: {t['font_body']}pt; background: transparent; }}")
        self.message.setStyleSheet(f"color: {t['overdue']}; font-size: {t['font_body']}pt; background: transparent;")
        self.link_label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;")


def show_purchase_detail(owner, order_id: int, *, today_fn: Callable[[], date] | None = None,
                         opener: Callable[[str], bool] | None = None) -> PurchaseDetailDialog | None:
    """Open (and keep a reference to) the detail window for ``order_id``. ``owner`` provides ``tokens``, ``_api`` and ``_runner``."""
    if getattr(owner, "_api", None) is None or getattr(owner, "_runner", None) is None or type(order_id) is not int or order_id < 1:
        return None
    previous = getattr(owner, "detail_dialog", None)
    if previous is not None:
        previous.close()
    kwargs = {}
    if today_fn is not None:
        kwargs["today_fn"] = today_fn
    if opener is not None:
        kwargs["opener"] = opener
    dialog = PurchaseDetailDialog(owner.tokens, owner._api, owner._runner, order_id, owner, **kwargs)
    owner.detail_dialog = dialog
    dialog.show()
    return dialog
