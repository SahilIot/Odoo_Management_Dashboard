from __future__ import annotations

from desktop.api.material_return_models import NOT_SYNCED, OK
from desktop.ui.table_section import ANY, LINK_COLUMN_WIDTH, RECENT_DATES, SERVICE_ORDER, TableSection, duration_text, ist_datetime
from desktop.ui.record_table import BADGE, FIGURE, REFERENCE, STAMP, Cell, Column

HEADING = "Material Return to Store — Pending More Than 24 Hours"
PAGE_SIZE = 25
COLUMNS = (Column("Order", 1.2, 130), Column("Company", 0.4, 76, fixed=True), Column("Created", 0.8, 150), Column("Pending for", 0.6, 100),
           Column("Current status", 0.8, 110), Column("Open in Odoo", 0, LINK_COLUMN_WIDTH, fixed=True))
HEADERS = tuple(c.title for c in COLUMNS)
OPEN_COLUMN = len(HEADERS) - 1
STATE_COLOURS = {"draft": "neutral", "waiting": "warning", "confirmed": "warning", "assigned": "info"}
EMPTY_TEXT = "No material return has been pending for more than 24 hours."
NOT_SYNCED_TEXT = "Not synced yet. The {company} orders have not been read completely. They appear after their first read, which the automatic sync does by itself."
NOT_CONFIRMED_TEXT = ("The {company} operation type Material Return to Store {company} is not confirmed: exactly one type with this name was expected in the "
                      "synchronised data. It may have another name in this Odoo database, so {company} orders may be missing.")

def warning_for(company: str, check: str) -> str | None:
    return None if check == OK else (NOT_SYNCED_TEXT if check == NOT_SYNCED else NOT_CONFIRMED_TEXT).format(company=company)

class MaterialReturnsSection(TableSection):
    OBJECT_NAME = "material_returns_section"
    NAME, HEADING, DESCRIPTION, REFRESH_NAME = "returns", HEADING, "Material returns pending more than 24 hours", "Refresh material returns"
    COLUMNS, EMPTY_TEXT = COLUMNS, EMPTY_TEXT
    NOTE = ("Only the operation types Material Return to Store NEI and Material Return to Store NEM are shown. An order is listed when more "
            "than 24 hours have passed since it was created and it is not Done or Cancelled. Later changes to the order do not restart the time.")
    SEARCH_HINT = "Search order number"
    STATUS_FILTER = ("Current status", ((ANY, "All statuses"), ("draft", "Draft"), ("waiting", "Waiting Another Operation"),
                                        ("confirmed", "Waiting"), ("assigned", "Ready")))
    DATE_FILTER = ("Created", RECENT_DATES)
    ORDERS = ((SERVICE_ORDER, "Oldest first"), ("newest", "Newest first"), ("reference", "Order A to Z"))

    def fetch(self, page, page_size, company):
        return self._api.list_material_returns(page=page, page_size=page_size, company=company)

    def page_size(self):
        return PAGE_SIZE

    def count_text(self, data):
        split = f"  ·  NEI {data.nei_total:,}, NEM {data.nem_total:,}" if data.problem is None and data.total == data.nei_total + data.nem_total else ""
        unreadable = f"  ·  {data.unreadable:,} open without a readable creation date or status, not listed" if data.unreadable else ""
        return f"{data.total:,} material return(s) pending more than 24 hours{split}{unreadable}"

    def status_of(self, o):
        return o.state

    def cells(self, o):
        return (Cell(o.number or "No number", REFERENCE), Cell(o.company), Cell(ist_datetime(o.created), STAMP),
                Cell(duration_text(o.pending_seconds), FIGURE), Cell(o.state_label, BADGE, STATE_COLOURS.get(o.state, "neutral")))

    def _show(self, records):
        super()._show(records)
        warnings = [warning_for(c, check) for c, check in (("NEI", self._data.nei_check), ("NEM", self._data.nem_check)) if self.view.company in (ANY, c)]
        if not any(warnings):
            return
        if self.rows:
            self.notice.show_message("notice", " ".join(filter(None, (*warnings, self.message.text()))))
        elif not self.total:
            self.notice.show_message("unsynced", " ".join(filter(None, warnings)))
        self.count_label.setText("")                         # no number here or in the page title: orders may still be missing
        self.updated.emit()

    def date_of(self, o):
        return o.created

    def sort_key(self, order):
        return {"newest": (lambda o: o.created, True), "reference": (lambda o: o.number, False)}[order]
