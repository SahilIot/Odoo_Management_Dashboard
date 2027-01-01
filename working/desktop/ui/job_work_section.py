from __future__ import annotations

from desktop.api.job_work_models import BY_CREATION, NO_DATE
from desktop.api.material_return_models import NOT_CONFIRMED, NOT_SYNCED as TYPE_NOT_SYNCED, OK
from desktop.ui.backorders_section import DATE_USED as BACKORDER_DATES, NOT_SYNCED, PRIORITIES, UNAVAILABLE_GROUP, UNAVAILABLE_TEXT
from desktop.ui.table_section import ANY, DASH, LINK_COLUMN_WIDTH, RECENT_DATES, SERVICE_ORDER, TableSection, duration_text, ist_datetime
from desktop.ui.record_table import BADGE, FIGURE, REFERENCE, STAMP, Cell, Column

HEADING = "JW Out"
PAGE_SIZE = 25
COLUMNS = (Column("Reference", 0.7, 96), Column("Company", 0, 72, fixed=True), Column("Source document", 0.8, 96, leaves=3), Column("Vendor", 1.5, 170),
           Column("Creation date", 0.4, 90), Column("Counted from", 0.4, 90), Column("Date used", 0.4, 82), Column("Delay", 0.3, 96), Column("Priority", 0, 94, fixed=True, leaves=1),
           Column("Status", 0, 88, fixed=True, leaves=2), Column("Open in Odoo", 0, LINK_COLUMN_WIDTH, fixed=True))
HEADERS = tuple(c.title for c in COLUMNS)
OPEN_COLUMN = len(HEADERS) - 1
EMPTY_TEXT = "No Job Work Out transfer has been waiting for 72 hours or more."
UNAVAILABLE_EMPTY_TEXT = "Every Ready Job Work Out transfer has a date to count from."
DATE_USED = {**BACKORDER_DATES, BY_CREATION: "Transfer creation"}
WARNINGS = {TYPE_NOT_SYNCED: NOT_SYNCED + ". The {company} Job Work Out transfers have not been read completely. They appear after their first read, which the automatic sync does by itself.",
            NOT_CONFIRMED: "Check type. The synchronised data does not hold exactly one operation type named {company}- Job Work Out, so {company} transfers may be missing. "
                           "There may be no open one at the moment, or the sync account may not see them."}
LINK_HINT = "Open this transfer in the source system."

def warning_for(company: str, check: str) -> str | None:
    return None if check == OK else WARNINGS[check].format(company=company)

class JobWorkSection(TableSection):
    OBJECT_NAME = "job_work_section"
    NAME, HEADING, DESCRIPTION, REFRESH_NAME = "jobwork", HEADING, "Ready Job Work Out transfers waiting 72 hours or more", "Refresh JW Out"
    COLUMNS, EMPTY_TEXT = COLUMNS, EMPTY_TEXT
    TRUNCATED_TEXT = "The cache holds only the first part of the transfers, so some may be missing."
    NOTE = ("A transfer of the types NEM- Job Work Out and NEI- Job Work Out is listed while it is Ready and 72 hours or more have passed. If it was split from another transfer (Back Order of), "
            "the delay counts from its own creation. Otherwise it counts from its change from Waiting to Ready in the source system's own status history. Transfers without "
            "that entry get no date and no delay: choose Date unavailable in the Delay date filter.")
    SEARCH_HINT = "Search transfer, document or vendor"
    GROUP_FILTER = ("Delay date", ((ANY, "Known, 72 hours or more"), (UNAVAILABLE_GROUP, UNAVAILABLE_TEXT)))
    VENDOR_FILTER = "Vendor"
    DATE_FILTER = ("Counted from", RECENT_DATES)
    ORDERS = ((SERVICE_ORDER, "Oldest first"), ("newest", "Newest first"), ("reference", "Reference A to Z"), ("vendor", "Vendor A to Z"))

    def fetch(self, page, page_size, company):
        return self._api.list_job_work(page=page, page_size=page_size, company=company, dates=NO_DATE if self.view.group == UNAVAILABLE_GROUP else None)

    def _empty_text(self):
        return UNAVAILABLE_EMPTY_TEXT if self.view.group == UNAVAILABLE_GROUP and self.view.company == ANY else super()._empty_text()

    def page_size(self):
        return PAGE_SIZE

    def count_text(self, data):
        if self.view.group == UNAVAILABLE_GROUP:
            return f"{data.total:,} Ready transfer(s) without a date to count from"
        more = f"  ·  {data.figures.unavailable:,} {UNAVAILABLE_TEXT.lower()}" if data.figures.unavailable else ""
        split = f"  ·  NEM {data.figures.nem:,}, NEI {data.figures.nei:,}" if self.view.company == ANY and data.figures.problem is None else ""
        return f"{data.total:,} transfer(s) waiting for 72 hours or more{split}{more}"

    def vendor_of(self, o):
        return str(o.vendor_id)

    def vendor_options(self):
        return None if self._data is None else tuple((str(i), name) for i, name in self._data.vendors)

    def cells(self, o):
        return (Cell(o.number or "No number", REFERENCE), Cell(o.company), Cell(o.source_document or DASH), Cell(o.vendor or "No vendor"), Cell(ist_datetime(o.created), STAMP),
                Cell(ist_datetime(o.since), STAMP), Cell(DATE_USED[o.basis]), Cell(DASH) if o.pending_seconds is None else Cell(duration_text(o.pending_seconds), FIGURE, "amber"),
                Cell(DASH) if o.severity is None else Cell(PRIORITIES[o.severity][0], BADGE, PRIORITIES[o.severity][1]), Cell(o.state_label, BADGE, "info"))

    def _link_cell(self, record):
        cell = super()._link_cell(record)
        if record.link is not None:
            cell.setToolTip(LINK_HINT)
        return cell

    def _show(self, records):
        super()._show(records)
        f = self._data.figures
        warnings = [warning_for(c, check) for c, check in (("NEM", f.nem_check), ("NEI", f.nei_check)) if self.view.company in (ANY, c)]
        if not any(warnings):
            return
        if self.rows:
            self.notice.show_message("notice", " ".join(filter(None, (*warnings, self.message.text()))))
        elif not self.total:
            self.notice.show_message("unsynced", " ".join(filter(None, warnings)))
            self.count_label.setText("")                     # no "0 records": the list may not be complete
            self.updated.emit()

    def date_of(self, o):
        return o.since

    def sort_key(self, order):
        return {"newest": (lambda o: o.since, True), "reference": (lambda o: o.number, False),
                "vendor": (lambda o: None if o.vendor is None else o.vendor.casefold(), False)}[order]
