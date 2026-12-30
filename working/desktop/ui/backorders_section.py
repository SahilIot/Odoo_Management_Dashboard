from __future__ import annotations

from desktop.api.backorder_models import BY_CREATION, BY_READY, NO_DATE
from desktop.ui.table_section import ANY, DASH, LINK_COLUMN_WIDTH, RECENT_DATES, SERVICE_ORDER, TableSection, duration_text, ist_datetime
from desktop.ui.record_table import BADGE, FIGURE, REFERENCE, STAMP, Cell, Column

HEADING = "PO Receipt — Backorders"
PAGE_SIZE = 25
COLUMNS = (Column("Reference", 0.7, 108), Column("Company", 0, 72, fixed=True, leaves=4), Column("Original receipt", 1.0, 100, leaves=1), Column("Purchase order", 0.7, 76, leaves=2),
           Column("Supplier", 1.5, 96), Column("Counted from", 0.4, 90), Column("Date used", 0.4, 74), Column("Delay", 0.3, 74), Column("Priority", 0, 94, fixed=True),
           Column("Status", 0.2, 80, leaves=3), Column("Open in Odoo", 0, LINK_COLUMN_WIDTH, fixed=True))
HEADERS = tuple(c.title for c in COLUMNS)
OPEN_COLUMN = len(HEADERS) - 1
STATE_COLOURS = {"draft": "neutral", "waiting": "warning", "confirmed": "warning", "assigned": "info"}
EMPTY_TEXT = "No backorder has been pending for 48 hours or more."
UNAVAILABLE_GROUP, UNAVAILABLE_TEXT = NO_DATE, "Date unavailable"
UNAVAILABLE_EMPTY_TEXT = "Every Ready receipt without a backorder link has a Waiting-to-Ready date."
DATE_USED = {BY_CREATION: "Order creation", BY_READY: "Waiting to Ready", NO_DATE: "No date"}
PRIORITIES = {"overdue": ("Overdue", "warning")}
NOT_SYNCED = "Not synced yet"
NOT_SYNCED_TEXT = f"{NOT_SYNCED}. The links between backorders and their original receipts have not been read completely. Run the receipt sync, then Refresh."

class BackordersSection(TableSection):
    OBJECT_NAME = "backorders_section"
    NAME, HEADING, DESCRIPTION, REFRESH_NAME = "backorder", HEADING, "PO receipt backorders pending 48 hours or more", "Refresh backorders"
    COLUMNS, EMPTY_TEXT = COLUMNS, EMPTY_TEXT
    NOTE = ("A backorder is the receipt created for the part of a delivery that had not arrived. The original receipt is the one it was split from, which can "
            "itself be a backorder. With an original receipt the delay counts from the order creation. Without one, a Ready receipt counts from its change from "
            "Waiting to Ready in the source system's own status history. Receipts without that entry get no date and no delay: choose Date unavailable in the "
            "Delay date filter. A receipt can also be listed under Delayed Orders.")
    SEARCH_HINT = "Search backorder, receipt, order or supplier"
    STATUS_FILTER = ("Status", ((ANY, "All statuses"), ("draft", "Draft"), ("waiting", "Waiting Another Operation"),
                                ("confirmed", "Waiting"), ("assigned", "Ready")))
    GROUP_FILTER = ("Delay date", ((ANY, "Known, 48 hours or more"), (UNAVAILABLE_GROUP, UNAVAILABLE_TEXT)))
    DATE_FILTER = ("Counted from", RECENT_DATES)
    ORDERS = ((SERVICE_ORDER, "Oldest first"), ("newest", "Newest first"), ("reference", "Reference A to Z"))

    def fetch(self, page, page_size, company):
        return self._api.list_backorders(page=page, page_size=page_size, company=company, dates=NO_DATE if self.view.group == UNAVAILABLE_GROUP else None)

    def _empty_text(self):
        if self.view.group == UNAVAILABLE_GROUP and self.view.company == ANY:
            return UNAVAILABLE_EMPTY_TEXT
        return super()._empty_text()

    def page_size(self):
        return PAGE_SIZE

    def count_text(self, data):
        if self.view.group == UNAVAILABLE_GROUP:
            return f"{data.total:,} Ready receipt(s) without a Waiting-to-Ready date"
        more = f"  ·  {data.unavailable_total:,} {UNAVAILABLE_TEXT.lower()}" if data.unavailable_total else ""
        return f"{data.total:,} backorder(s) pending for 48 hours or more{more}"

    def status_of(self, o):
        return o.state

    def cells(self, o):
        return (Cell(o.number or "No number", REFERENCE), Cell(o.company), Cell(o.original or DASH), Cell(o.purchase_order or DASH),
                Cell(o.supplier or "No supplier"), Cell(ist_datetime(o.since), STAMP), Cell(DATE_USED[o.basis]),
                Cell(DASH) if o.pending_seconds is None else Cell(duration_text(o.pending_seconds), FIGURE),
                Cell(DASH) if o.severity is None else Cell(PRIORITIES[o.severity][0], BADGE, PRIORITIES[o.severity][1]),
                Cell(o.state_label, BADGE, STATE_COLOURS.get(o.state, "neutral")))

    def _show(self, records):
        super()._show(records)
        if self._data.synced:
            return
        if self.rows:
            self.notice.show_message("notice", " ".join(filter(None, (NOT_SYNCED_TEXT, self.message.text()))))
        elif not self.total:
            self.notice.show_message("unsynced", NOT_SYNCED_TEXT)
            self.count_label.setText("")                     # no "0 records": the links have not been read
            self.updated.emit()

    def date_of(self, o):
        return o.since

    def sort_key(self, order):
        return {"newest": (lambda o: o.since, True), "reference": (lambda o: o.number, False)}[order]
