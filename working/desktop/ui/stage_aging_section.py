
from __future__ import annotations

from desktop.api.aging_models import ORIGIN_SOURCE
from desktop.api.purchase_models import ALERT_MODEL
from desktop.ui.table_section import DASH, LINK_COLUMN_WIDTH, RECENT_DATES, SERVICE_ORDER, TableSection, duration_text, ist_datetime
from desktop.ui.record_table import BADGE, FIGURE, REFERENCE, STAMP, Cell, Column

HEADING = "Incoming Quality Alert — Stage Aging"
PAGE_SIZE = 25
COLUMNS = (Column("Alert", 0.4, 82), Column("Company", 0.3, 76, fixed=True), Column("Purchase order", 0.4, 72), Column("Receipt", 0.8, 92), Column("Supplier", 1.4, 90),
           Column("Product", 1.4, 90), Column("Current QC stage", 0.3, 138), Column("Stage entry date", 0.4, 86),
           Column("Days in current stage", 0.3, 90), Column("Open in Odoo", 0, LINK_COLUMN_WIDTH, fixed=True))
HEADERS = tuple(c.title for c in COLUMNS)
OPEN_COLUMN = len(HEADERS) - 1
STATUS_MARK = " *"
STAGE_COLOURS = {"new": "info", "confirmed": "warning", "action proposed": "normal"}      # every other stage is shown in neutral grey
EMPTY_TEXT = "No Incoming Quality Alert has been in its current stage for 3 days or more."
OBSERVED_NOTE = ("Only alerts that have stayed in their current stage for 3 days (72 hours) or more are listed; Solved alerts are not. The time in the "
                 "stage is counted from the moment the alert entered that stage and restarts whenever the stage changes. A time marked * comes "
                 "from Odoo's own status time, which adds up earlier visits to the same stage, so it can be longer than the latest stay. An age labelled Unverified is as of the last successful confirmation, so it can read under 3 days.")
UNVERIFIED = "Unverified"
UNVERIFIED_TIP = "Unverified: the latest sync could not confirm this alert, so its age stops at the last confirmation."
STATUS_TIP = "From Odoo's status time: it adds up all earlier visits to this stage, so the latest stay may be shorter."


class StageAgingSection(TableSection):
    OBJECT_NAME = "stage_aging_section"
    NAME, HEADING, DESCRIPTION, REFRESH_NAME = "aging", HEADING, "Incoming Quality Alert stage aging", "Refresh stage aging"
    COLUMNS, EMPTY_TEXT, NOTE, LINK_MODEL = COLUMNS, EMPTY_TEXT, OBSERVED_NOTE, ALERT_MODEL
    SEARCH_HINT = "Search alert, stage, order, supplier or product"
    DATE_FILTER = ("Stage entry date", RECENT_DATES)
    ORDERS = ((SERVICE_ORDER, "Longest in stage first"), ("newest", "Newest in stage first"), ("stage", "Stage A to Z"),
              ("reference", "Alert number A to Z"))

    def fetch(self, page, page_size, company):
        return self._api.list_incoming_qc_aging(page=page, page_size=page_size, company=company)

    def page_size(self):
        return PAGE_SIZE

    def count_text(self, data):
        return f"{data.total:,} alert(s) in their current stage for 3 days or more"

    def cells(self, o):
        from_odoo = o.entry_origin == ORIGIN_SOURCE
        tip = " ".join(filter(None, (None if o.verified else UNVERIFIED_TIP, STATUS_TIP if from_odoo else None))) or None
        return (Cell(o.alert or DASH, REFERENCE), Cell(o.company or DASH), Cell(o.purchase_order or DASH), Cell(o.receipt or DASH), Cell(o.supplier or DASH),
                Cell(o.product or DASH), Cell(o.stage, BADGE, STAGE_COLOURS.get(o.stage.casefold(), "neutral")), Cell(ist_datetime(o.stage_entry), STAMP),
                Cell(duration_text(o.seconds_in_stage) + (STATUS_MARK if from_odoo else ""), FIGURE, "rose",
                     suffix="" if o.verified else "\n" + UNVERIFIED, tip=tip))

    def date_of(self, o):
        return o.stage_entry

    def sort_key(self, order):
        return {"newest": (lambda o: o.seconds_in_stage, False), "stage": (lambda o: o.stage.casefold(), False),
                "reference": (lambda o: o.alert, False)}[order]
