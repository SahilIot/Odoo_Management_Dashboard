"""GR Entries - Pending 3+ Days: GR entries still open that were created 3 days or more ago, oldest first.

The age comes from the service. The last column opens the entry in the source system; the link is re-checked before it is used. Read-only.
"""
from __future__ import annotations

from desktop.ui.table_section import ANY, DASH, LINK_COLUMN_WIDTH, RECENT_DATES, SERVICE_ORDER, TableSection, ist_datetime
from desktop.ui.record_table import BADGE, FIGURE, REFERENCE, STAMP, Cell, Column

HEADING = "GR Entries — Pending 3+ Days"
PAGE_SIZE = 25
COLUMNS = (Column("GR entry", 0.7, 96), Column("Purchase order", 0.4, 76), Column("Supplier", 1.5, 98), Column("Creation date", 0.4, 104),
           Column("Days pending", 0.3, 72), Column("Current status", 0.6, 92), Column("Source location", 1.1, 96),
           Column("Destination location", 1.0, 96), Column("Open in Odoo", 0, LINK_COLUMN_WIDTH, fixed=True))
HEADERS = tuple(c.title for c in COLUMNS)
OPEN_COLUMN = len(HEADERS) - 1
STATE_COLOURS = {"draft": "neutral", "waiting": "warning", "confirmed": "warning", "assigned": "info"}
EMPTY_TEXT = "No GR entry has been pending for 3 days or more."


class GrEntriesSection(TableSection):
    OBJECT_NAME = "gr_entries_section"
    NAME, HEADING, DESCRIPTION, REFRESH_NAME = "gr", HEADING, "GR entries pending 3+ days", "Refresh GR entries"
    COLUMNS, EMPTY_TEXT = COLUMNS, EMPTY_TEXT
    TRUNCATED_TEXT = "The cache holds only the first part of the receipts, so some entries may be missing."
    SEARCH_HINT = "Search GR entry, order, supplier or location"
    STATUS_FILTER = ("Current status", ((ANY, "All statuses"), ("draft", "Draft"), ("waiting", "Waiting Another Operation"),
                                        ("confirmed", "Waiting"), ("assigned", "Ready")))
    DATE_FILTER = ("Creation date", RECENT_DATES)
    ORDERS = ((SERVICE_ORDER, "Oldest first"), ("newest", "Newest first"), ("reference", "GR number A to Z"))

    def fetch(self, page, page_size):
        return self._api.list_gr_pending(page=page, page_size=page_size)

    def page_size(self):
        return PAGE_SIZE

    def count_text(self, data):
        return f"{data.total:,} matching GR entry(ies)"

    def status_of(self, o):
        return o.state

    def cells(self, o):
        return (Cell(o.number or "No number", REFERENCE), Cell(o.purchase_order or DASH), Cell(o.supplier or "No supplier"),
                Cell(ist_datetime(o.created), STAMP), Cell(f"{o.days_pending:,}", FIGURE, suffix=" day" if o.days_pending == 1 else " days"),
                Cell(o.state_label, BADGE, STATE_COLOURS.get(o.state, "neutral")), Cell(o.source_location or DASH), Cell(o.destination_location or DASH))

    def date_of(self, o):
        return o.created

    def sort_key(self, order):
        return {"newest": (lambda o: o.created, True), "reference": (lambda o: o.number, False)}[order]
