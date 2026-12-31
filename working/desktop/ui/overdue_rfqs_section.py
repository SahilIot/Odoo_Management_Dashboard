from __future__ import annotations

from desktop.api.purchase_models import ORDER_MODEL
from desktop.api.rfq_models import RFQ, RFQ_SENT
from desktop.ui.table_section import ANY, LINK_COLUMN_WIDTH, SERVICE_ORDER, TableSection, duration_text, ist_datetime
from desktop.ui.record_table import BADGE, FIGURE, REFERENCE, STAMP, Cell, Column

HEADING = "Overdue RFQs"
PAGE_SIZE = 25
COLUMNS = (Column("Purchase order", 0.7, 104), Column("Vendor", 1.6, 110), Column("Company", 0.2, 76), Column("Current status", 0.3, 102), Column("Creation date", 0.4, 90),
           Column("Age (days)", 0.2, 66, leaves=1), Column("Overdue duration", 0.3, 100), Column("Open in Odoo", 0, LINK_COLUMN_WIDTH, fixed=True))
HEADERS = tuple(c.title for c in COLUMNS)
OPEN_COLUMN = len(HEADERS) - 1
STATE_COLOURS = {RFQ: "neutral", RFQ_SENT: "info"}
EMPTY_TEXT = "No RFQ has been open for 72 hours or more."
NOT_SYNCED = "Not synced yet"
NOT_SYNCED_TEXT = f"{NOT_SYNCED}. The open RFQs have not been read completely. They appear after their first read, which the automatic sync does by itself."
LINK_HINT = "Open this purchase order in the source system."

class OverdueRfqsSection(TableSection):
    OBJECT_NAME = "overdue_rfqs_section"
    NAME, HEADING, DESCRIPTION, REFRESH_NAME = "rfq", HEADING, "Purchase orders in the status RFQ or RFQ Sent for 72 hours or more", "Refresh overdue RFQs"
    COLUMNS, EMPTY_TEXT, LINK_MODEL = COLUMNS, EMPTY_TEXT, ORDER_MODEL
    TRUNCATED_TEXT = "There are more open RFQs than this list can hold, so some may be missing."
    NOTE = ("A purchase order is listed while its status is RFQ or RFQ Sent and 72 hours or more have passed since it was created. Later changes do not restart the "
            "time. Overdue duration is the time beyond those 72 hours. When the order is confirmed, cancelled or sent for approval, it leaves this list with the next sync.")
    SEARCH_HINT = "Search purchase order or vendor"
    STATUS_FILTER = ("RFQ status", ((ANY, "All statuses"), (RFQ, "RFQ"), (RFQ_SENT, "RFQ Sent")))
    VENDOR_FILTER = "Vendor"
    ORDERS = ((SERVICE_ORDER, "Oldest first"), ("newest", "Newest first"), ("reference", "Order A to Z"), ("vendor", "Vendor A to Z"))

    def fetch(self, page, page_size, company):
        return self._api.list_overdue_rfqs(page=page, page_size=page_size, company=company)

    def page_size(self):
        return PAGE_SIZE

    def count_text(self, data):
        undated = f"  ·  {data.figures.undated:,} open without a readable creation date, not listed" if data.figures.undated else ""
        return f"{data.total:,} RFQ(s) open for 72 hours or more{undated}"

    def status_of(self, o):
        return o.state

    def vendor_of(self, o):
        return str(o.vendor_id)

    def vendor_options(self):
        return None if self._data is None else tuple((str(i), name) for i, name in self._data.vendors)

    def cells(self, o):
        return (Cell(o.number or "No number", REFERENCE), Cell(o.vendor or "No vendor"), Cell(o.company), Cell(o.state_label, BADGE, STATE_COLOURS[o.state]),
                Cell(ist_datetime(o.created), STAMP), Cell(f"{o.age_days:,}", FIGURE),
                Cell(duration_text(o.overdue_seconds), FIGURE, "amber"))

    def _link_cell(self, record):
        cell = super()._link_cell(record)
        if record.link is not None:
            cell.setToolTip(LINK_HINT)
        return cell

    def _show(self, records):
        super()._show(records)
        if self._data.synced:
            return
        if self.rows:
            self.notice.show_message("notice", " ".join(filter(None, (NOT_SYNCED_TEXT, self.message.text()))))
        elif not self.total:
            self.notice.show_message("unsynced", NOT_SYNCED_TEXT)
            self.count_label.setText("")                     # no "0 records": nothing has been read
            self.updated.emit()

    def sort_key(self, order):
        return {"newest": (lambda o: o.created, True), "reference": (lambda o: o.number, False),
                "vendor": (lambda o: None if o.vendor is None else o.vendor.casefold(), False)}[order]
