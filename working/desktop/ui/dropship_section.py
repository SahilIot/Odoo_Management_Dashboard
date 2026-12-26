
from __future__ import annotations
from desktop.ui.incoming_qc_section import products_text
from desktop.ui.table_section import ANY, DASH, LINK_COLUMN_WIDTH, RECENT_DATES, SERVICE_ORDER, TableSection, duration_text, ist_datetime
from desktop.ui.record_table import BADGE, FIGURE, REFERENCE, STAMP, Cell, Column

HEADING = "NEI Dropship — Delayed Orders"
PAGE_SIZE = 25
COLUMNS = (Column("Dropship", 0.6, 96), Column("Company", 0.3, 76, fixed=True), Column("Purchase order", 0.8, 104), Column("Sales order", 0.5, 80),
           Column("Supplier", 1.4, 100), Column("Product", 1.5, 100), Column("Scheduled date", 0.4, 104), Column("Delayed by", 0.3, 100, fixed=True),
           Column("Status", 0.4, 84), Column("Open in Odoo", 0, LINK_COLUMN_WIDTH, fixed=True))
HEADERS = tuple(c.title for c in COLUMNS)
OPEN_COLUMN = len(HEADERS) - 1
STATE_COLOURS = {"draft": "neutral", "waiting": "warning", "confirmed": "warning", "assigned": "info"}
EMPTY_TEXT = "No NEI Dropship order is 24 hours or more past its Scheduled Date."
NOT_SYNCED = "Not synced yet"
NOT_SYNCED_TEXT = f"{NOT_SYNCED}. The NEI Dropship orders have not been read completely. Run the receipt sync, then Refresh."
SYNC_FAILED = "Sync failed"
SYNC_FAILED_TEXT = "The last receipt sync did not finish, so this list may be out of date. Run the receipt sync again, then Refresh."

class DropshipSection(TableSection):
    OBJECT_NAME = "dropship_section"
    NAME, HEADING, DESCRIPTION, REFRESH_NAME = "dropship", HEADING, "NEI Dropship orders 24 hours or more overdue", "Refresh dropship orders"
    COLUMNS, EMPTY_TEXT = COLUMNS, EMPTY_TEXT
    NOTE = ("An order is listed when 24 hours or more have passed since its Scheduled Date and it is not Done or Cancelled. If the date is changed in the "
            "source system, the delay is counted from the new date. A dash under Product means its product lines have not been synchronised yet.")
    SEARCH_HINT = "Search dropship, order, supplier or product"
    COMPANIES = ((ANY, "NEI"),)                          # this list holds one company only
    STATUS_FILTER = ("Status", ((ANY, "All statuses"), ("draft", "Draft"), ("waiting", "Waiting Another Operation"),
                                ("confirmed", "Waiting"), ("assigned", "Ready")))
    DATE_FILTER = ("Scheduled date", RECENT_DATES)
    ORDERS = ((SERVICE_ORDER, "Longest overdue first"), ("newest", "Most recently due first"), ("reference", "Dropship A to Z"))

    def fetch(self, page, page_size, company):
        return self._api.list_dropship_delayed(page=page, page_size=page_size, company=company)

    def page_size(self):
        return PAGE_SIZE

    def count_text(self, data):
        undated = f"  ·  {data.undated:,} open without a Scheduled Date, not listed" if data.undated else ""
        return f"{data.total:,} dropship order(s) 24 hours or more overdue{undated}"

    def status_of(self, o):
        return o.state

    def cells(self, o):
        return (Cell(o.number or "No number", REFERENCE), Cell(o.company), Cell(o.purchase_order or DASH), Cell(o.sales_order or DASH),
                Cell(o.supplier or "No supplier"), Cell(products_text(o.products, o.product_count)), Cell(ist_datetime(o.scheduled_date), STAMP),
                Cell(duration_text(o.overdue_seconds), FIGURE, "amber"), Cell(o.state_label, BADGE, STATE_COLOURS.get(o.state, "neutral")))

    def _show(self, records):
        super()._show(records)
        warning = NOT_SYNCED_TEXT if not self._data.synced else SYNC_FAILED_TEXT if self._data.last_failed else None
        if warning is None:
            return
        if self.rows:
            self.notice.show_message("notice", " ".join(filter(None, (warning, self.message.text()))))
        elif not self.total:
            self.notice.show_message("unsynced", warning)
            if not self._data.synced:
                self.count_label.setText("")             # no "0 records": the orders have not been read
                self.updated.emit()

    def date_of(self, o):
        return o.scheduled_date

    def sort_key(self, order):
        return {"newest": (lambda o: o.scheduled_date, True), "reference": (lambda o: o.number, False)}[order]
