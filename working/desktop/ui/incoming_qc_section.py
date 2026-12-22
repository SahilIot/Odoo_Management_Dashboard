"""Incoming QC NEM: every receipt that is Ready now, with the time the DASHBOARD has observed it Ready and a 48-hour mark.

The Ready time is what this dashboard saw during its synchronisations, never a verified source-system transition time; receipts that were
already Ready when tracking began are counted from the first time the dashboard saw them and are marked with an asterisk. The small bar under
the time shows how much of the 48 hours has passed. The last column opens the receipt in the source system through a link the service built
from the record's own id; it is re-checked before it is used. Read-only.
"""
from __future__ import annotations

from desktop.api.incoming_models import ORIGIN_BASELINE
from desktop.ui.nem_delays_section import ist_date
from desktop.ui.table_section import ANY, DASH, LINK_COLUMN_WIDTH, RECENT_DATES, SERVICE_ORDER, TableSection, duration_text, ist_datetime
from desktop.ui.record_table import BADGE, FIGURE, REFERENCE, STAMP, Cell, Column

HEADING = "Incoming QC NEM — Ready receipts"
PAGE_SIZE = 25
COLUMNS = (Column("Receipt", 0.7, 96), Column("Order / origin", 0.5, 68), Column("Supplier", 1.4, 96), Column("Products", 1.8, 100),
           Column("Scheduled date", 0.3, 84), Column("Ready since (observed)", 0.3, 104), Column("Observed in Ready", 0.4, 86),
           Column("48 hours", 0.3, 95), Column("Open in Odoo", 0, LINK_COLUMN_WIDTH, fixed=True))
HEADERS = tuple(c.title for c in COLUMNS)
OPEN_COLUMN = len(HEADERS) - 1
REACHED_TEXT, NOT_YET_TEXT = "Reached", "Not yet"
MARK_SECONDS = 48 * 3600                                 # only scales the small progress bar; whether 48 hours are reached comes from the service
BASELINE_MARK = " *"
EMPTY_TEXT = "No Incoming QC NEM receipt is Ready right now."
OBSERVED_NOTE = ("Ready times are observed by this dashboard during synchronisation. They are not verified source-system transition times. "
                 "A receipt that was already Ready when tracking began (marked *) is counted from the first time the dashboard saw it, "
                 "so its real Ready time is unknown and may be earlier.")
BASELINE_TIP = "First seen already Ready by the dashboard: the real Ready time is unknown and may be earlier."


def products_text(products: tuple[str, ...], count: int) -> str:
    if not products:
        return DASH
    more = count - len(products)
    return ", ".join(products) + (f" (+{more} more)" if more > 0 else "")


class IncomingQcSection(TableSection):
    OBJECT_NAME = "incoming_qc_section"
    NAME, HEADING, DESCRIPTION, REFRESH_NAME = "incoming", HEADING, "Incoming QC NEM ready receipts", "Refresh incoming receipts"
    COLUMNS, EMPTY_TEXT, NOTE = COLUMNS, EMPTY_TEXT, OBSERVED_NOTE
    SEARCH_HINT = "Search receipt, order, supplier or product"
    STATUS_FILTER = ("48-hour mark", ((ANY, "All receipts"), (REACHED_TEXT, "48 hours reached"), (NOT_YET_TEXT, "Under 48 hours")))
    DATE_FILTER = ("Ready since (observed)", RECENT_DATES)
    ORDERS = ((SERVICE_ORDER, "Longest in Ready first"), ("newest", "Newest in Ready first"), ("early", "Earliest scheduled date"),
              ("reference", "Receipt number A to Z"))

    def fetch(self, page, page_size):
        return self._api.list_incoming_qc_ready(page=page, page_size=page_size)

    def page_size(self):
        return PAGE_SIZE

    def count_text(self, data):
        return f"{data.total:,} Ready receipt(s)  ·  {data.reached_total:,} at 48 hours or more"

    def status_of(self, o):
        return REACHED_TEXT if o.reached_48h else NOT_YET_TEXT

    def cells(self, o):
        baseline = o.ready_origin == ORIGIN_BASELINE
        state = "amber" if o.reached_48h else "neutral"
        return (Cell(o.number or "No number", REFERENCE), Cell(o.purchase_order or o.origin or DASH), Cell(o.supplier or "No supplier"),
                Cell(products_text(o.products, o.product_count)), Cell(ist_date(o.scheduled_date), STAMP),
                Cell(ist_datetime(o.ready_since) + (BASELINE_MARK if baseline else ""), STAMP, tip=BASELINE_TIP if baseline else None),
                Cell(duration_text(o.observed_seconds), FIGURE, state, progress=o.observed_seconds / MARK_SECONDS),
                Cell(self.status_of(o), BADGE, state))

    def date_of(self, o):
        return o.ready_since

    def sort_key(self, order):
        return {"newest": (lambda o: o.observed_seconds, False), "early": (lambda o: o.scheduled_date, False),
                "reference": (lambda o: o.number, False)}[order]
