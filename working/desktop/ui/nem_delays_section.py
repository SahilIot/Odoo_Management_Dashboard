"""PO Receipt NEM - Delayed Orders: every PO Receipts NEM receipt whose Odoo Delay Count is 5 or more, highest first.

The Delay Count is the stored Odoo number, never calculated here. The last column opens the receipt record in the source system through a
link the service built from the record's own id; it is re-checked before it is used. Read-only.
"""
from __future__ import annotations

from desktop.ui.formatting import IST, parse_utc
from desktop.ui.table_section import ANY, DASH, LINK_COLUMN_WIDTH, SERVICE_ORDER, TableSection
from desktop.ui.record_table import BADGE, FIGURE, REFERENCE, STAMP, Cell, Column

HEADING = "PO Receipt NEM — Delayed Orders"
PAGE_SIZE = 25
COLUMNS = (Column("Receipt / Order", 1.0, 116), Column("Supplier", 1.7, 120), Column("Delay Count", 0.4, 84), Column("Receipt status", 0.6, 92),
           Column("Scheduled date", 0.6, 100), Column("Purchase order", 0.7, 84), Column("Responsible", 1.0, 90),
           Column("Open in Odoo", 0, LINK_COLUMN_WIDTH, fixed=True))
HEADERS = tuple(c.title for c in COLUMNS)
OPEN_COLUMN = len(HEADERS) - 1
EMPTY_TEXT = "No Ready PO Receipts NEM receipt has a Delay Count of 5 or more."


def ist_date(iso_utc: str | None) -> str:
    """'2026-12-06T08:00:00Z' -> '2026-12-06' as the calendar date in Asia/Kolkata. Missing or unreadable -> a dash."""
    moment = parse_utc(iso_utc)
    return DASH if moment is None else (moment + IST).date().isoformat()


class NemDelaysSection(TableSection):
    OBJECT_NAME = "nem_delays_section"
    NAME, HEADING, DESCRIPTION, REFRESH_NAME = "nem", HEADING, "PO Receipt NEM delayed orders", "Refresh delayed orders"
    COLUMNS, EMPTY_TEXT = COLUMNS, EMPTY_TEXT
    SEARCH_HINT = "Search receipt, order, supplier or person"
    DATE_FILTER = ("Scheduled date", ((ANY, "Any scheduled date"), ("past", "Scheduled before today"), ("ahead", "Scheduled today or later")))
    ORDERS = ((SERVICE_ORDER, "Highest Delay Count first"), ("low", "Lowest Delay Count first"), ("early", "Earliest scheduled date"),
              ("late", "Latest scheduled date"), ("reference", "Receipt number A to Z"))

    def fetch(self, page, page_size):
        return self._api.list_nem_delays(page=page, page_size=page_size)

    def page_size(self):
        return PAGE_SIZE

    def count_text(self, data):
        return f"{data.total:,} matching receipt(s)"

    def cells(self, o):
        return (Cell(o.number or "No number", REFERENCE), Cell(o.supplier or "No supplier"), Cell(f"{o.delay_count:,}", FIGURE, "coral"),
                Cell(o.state_label, BADGE, "info"), Cell(ist_date(o.scheduled_date), STAMP), Cell(o.purchase_order or DASH),
                Cell(o.responsible or "Not assigned"))

    def date_of(self, o):
        return o.scheduled_date

    def sort_key(self, order):
        return {"low": (lambda o: o.delay_count, False), "early": (lambda o: o.scheduled_date, False), "late": (lambda o: o.scheduled_date, True),
                "reference": (lambda o: o.number, False)}[order]
