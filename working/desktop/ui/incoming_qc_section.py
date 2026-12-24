
from __future__ import annotations

from desktop.api.incoming_models import ORIGIN_SOURCE_HISTORY
from desktop.ui.nem_delays_section import ist_date
from desktop.ui.table_section import ANY, DASH, LINK_COLUMN_WIDTH, RECENT_DATES, SERVICE_ORDER, TableSection, duration_text, ist_datetime
from desktop.ui.record_table import FIGURE, REFERENCE, STAMP, Cell, Column

HEADING = "Incoming QC — Ready receipts"
PAGE_SIZE = 25
COLUMNS = (Column("Receipt", 0.7, 96), Column("Company", 0.3, 76, fixed=True), Column("Order / origin", 0.5, 68), Column("Supplier", 1.4, 96), Column("Products", 1.8, 100),
           Column("Scheduled date", 0.3, 84), Column("Waiting since (observed)", 0.3, 104), Column("Ready since", 0.3, 138, fixed=True), Column("Time in Ready", 0, 170, fixed=True),
           Column("Open in Odoo", 0, LINK_COLUMN_WIDTH, fixed=True))
HEADERS = tuple(c.title for c in COLUMNS)
OPEN_COLUMN = len(HEADERS) - 1
MARK_SECONDS = 48 * 3600                                 # only scales the small progress bar; whether 48 hours are reached comes from the service
EMPTY_TEXT = "No Incoming QC receipt has been Ready for more than 48 hours."
UNVERIFIED_TEXT = "Historically Unverified"
UNKNOWN_TEXT = "Unknown"
UNVERIFIED_GROUP = "unverified"
UNVERIFIED_EMPTY_TEXT = "No Ready Incoming QC receipt is Historically Unverified."
OBSERVED_NOTE = ("Ready since and time in Ready come from the source system's own status history (Waiting to Ready). "
                 "Historically Unverified receipts are Ready now but have no verifiable history: no time or duration is shown "
                 "for them and they are not part of the 48-hour results. Choose them in the History filter. "
                 "Waiting since is observed by this dashboard during synchronisation.")


def ready_cells(o) -> tuple[Cell, Cell]:
    if o.ready_origin != ORIGIN_SOURCE_HISTORY:
        return Cell(UNKNOWN_TEXT), Cell(UNVERIFIED_TEXT, FIGURE, "amber")
    return (Cell(ist_datetime(o.ready_since), STAMP),
            Cell(duration_text(o.observed_seconds), FIGURE, "amber", progress=o.observed_seconds / MARK_SECONDS))


def products_text(products: tuple[str, ...], count: int) -> str:
    if not products:
        return DASH
    more = count - len(products)
    return ", ".join(products) + (f" (+{more} more)" if more > 0 else "")


class IncomingQcSection(TableSection):
    OBJECT_NAME = "incoming_qc_section"
    NAME, HEADING, DESCRIPTION, REFRESH_NAME = "incoming", HEADING, "Incoming QC ready receipts", "Refresh incoming receipts"
    COLUMNS, EMPTY_TEXT, NOTE = COLUMNS, EMPTY_TEXT, OBSERVED_NOTE
    SEARCH_HINT = "Search receipt, order, supplier or product"
    DATE_FILTER = ("Ready since", RECENT_DATES)
    GROUP_FILTER = ("History", ((ANY, "Verified, over 48 hours"), (UNVERIFIED_GROUP, UNVERIFIED_TEXT)))
    ORDERS = ((SERVICE_ORDER, "Longest in Ready first"), ("newest", "Newest in Ready first"), ("early", "Earliest scheduled date"),
              ("reference", "Receipt number A to Z"))

    def fetch(self, page, page_size, company):
        history = UNVERIFIED_GROUP if self.view.group == UNVERIFIED_GROUP else None
        return self._api.list_incoming_qc_ready(page=page, page_size=page_size, company=company, history=history)

    def _empty_text(self):
        if self.view.group == UNVERIFIED_GROUP and self.view.company == ANY:
            return UNVERIFIED_EMPTY_TEXT
        return super()._empty_text()

    def page_size(self):
        return PAGE_SIZE

    def count_text(self, data):
        if self.view.group == UNVERIFIED_GROUP:
            return f"{data.total:,} Historically Unverified receipt(s)"
        more = f"  ·  {data.unverified_total:,} {UNVERIFIED_TEXT}" if data.unverified_total else ""
        return f"{data.total:,} receipt(s) Ready for more than 48 hours{more}"

    def cells(self, o):
        return (Cell(o.number or "No number", REFERENCE), Cell(o.company), Cell(o.purchase_order or o.origin or DASH),
                Cell(o.supplier or "No supplier"), Cell(products_text(o.products, o.product_count)), Cell(ist_date(o.scheduled_date), STAMP),
                Cell(ist_datetime(o.waiting_since), STAMP), *ready_cells(o))

    def date_of(self, o):
        return o.ready_since

    def sort_key(self, order):
        return {"newest": (lambda o: o.observed_seconds, False), "early": (lambda o: o.scheduled_date, False),
                "reference": (lambda o: o.number, False)}[order]
