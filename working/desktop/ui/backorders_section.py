from __future__ import annotations

from desktop.ui.table_section import ANY, DASH, LINK_COLUMN_WIDTH, RECENT_DATES, SERVICE_ORDER, TableSection, duration_text, ist_datetime
from desktop.ui.record_table import BADGE, FIGURE, REFERENCE, STAMP, Cell, Column

HEADING = "PO Receipt — Backorders"
PAGE_SIZE = 25
COLUMNS = (Column("Backorder", 0.7, 110), Column("Company", 0.3, 76, fixed=True), Column("Original receipt", 0.7, 110), Column("Purchase order", 0.9, 100),
           Column("Supplier", 1.5, 110), Column("Created", 0.4, 104), Column("Pending for", 0.3, 88), Column("Status", 0.5, 84),
           Column("Open in Odoo", 0, LINK_COLUMN_WIDTH, fixed=True))
HEADERS = tuple(c.title for c in COLUMNS)
OPEN_COLUMN = len(HEADERS) - 1
STATE_COLOURS = {"draft": "neutral", "waiting": "warning", "confirmed": "warning", "assigned": "info"}
EMPTY_TEXT = "No backorder has been pending for 48 hours or more."
NOT_SYNCED = "Not synced yet"
NOT_SYNCED_TEXT = f"{NOT_SYNCED}. The links between backorders and their original receipts have not been read completely. Run the receipt sync, then Refresh."

class BackordersSection(TableSection):
    OBJECT_NAME = "backorders_section"
    NAME, HEADING, DESCRIPTION, REFRESH_NAME = "backorder", HEADING, "PO receipt backorders pending 48 hours or more", "Refresh backorders"
    COLUMNS, EMPTY_TEXT = COLUMNS, EMPTY_TEXT
    NOTE = ("A backorder is the receipt created for the part of a delivery that had not arrived. The original receipt is the one it was split from, which can "
            "itself be a backorder. The time is counted from the creation of the backorder. A receipt can also be listed under Delayed Orders.")
    SEARCH_HINT = "Search backorder, receipt, order or supplier"
    STATUS_FILTER = ("Status", ((ANY, "All statuses"), ("draft", "Draft"), ("waiting", "Waiting Another Operation"),
                                ("confirmed", "Waiting"), ("assigned", "Ready")))
    DATE_FILTER = ("Created", RECENT_DATES)
    ORDERS = ((SERVICE_ORDER, "Oldest first"), ("newest", "Newest first"), ("reference", "Backorder A to Z"))

    def fetch(self, page, page_size, company):
        return self._api.list_backorders(page=page, page_size=page_size, company=company)

    def page_size(self):
        return PAGE_SIZE

    def count_text(self, data):
        return f"{data.total:,} backorder(s) pending for 48 hours or more"

    def status_of(self, o):
        return o.state

    def cells(self, o):
        return (Cell(o.number or "No number", REFERENCE), Cell(o.company), Cell(o.original or DASH), Cell(o.purchase_order or DASH),
                Cell(o.supplier or "No supplier"), Cell(ist_datetime(o.created), STAMP), Cell(duration_text(o.pending_seconds), FIGURE),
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
        return o.created

    def sort_key(self, order):
        return {"newest": (lambda o: o.created, True), "reference": (lambda o: o.number, False)}[order]
