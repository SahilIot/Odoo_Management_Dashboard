
from __future__ import annotations

from desktop.api.aging_models import NEVER_SYNCED, ORIGIN_SOURCE, SYNC_UNKNOWN
from desktop.api.purchase_models import ALERT_MODEL
from desktop.ui.table_section import ANY, DASH, LINK_COLUMN_WIDTH, RECENT_DATES, SERVICE_ORDER, TableSection, duration_text, ist_datetime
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

NOT_SYNCED, SYNC_FAILED, NOT_RECORDED = "Not synced yet", "Sync failed", "Sync status not recorded"


def sync_state(sync, company: str = ANY) -> tuple[str | None, str, bool]:
    """(state, the companies it is about, whether the last attempt failed). The state is None when there is nothing to say."""
    shown = [s for s in sync if company in (ANY, s.company)]
    failed = any(s.last_failed for s in shown)
    for state, value in ((NOT_SYNCED, NEVER_SYNCED), (SYNC_FAILED, None), (NOT_RECORDED, SYNC_UNKNOWN)):
        names = [s.company for s in shown if (s.last_failed if value is None else s.synced == value)]
        if names:
            return state, " and ".join(names), failed
    return None, "", False


def sync_text(state: str, names: str, failed: bool) -> str:
    if state == NOT_SYNCED:
        return (f"{NOT_SYNCED}: {names}. Quality alerts for {names} have never been synchronised, so none can be listed."
                + (" The last sync attempt failed." if failed else ""))
    if state == SYNC_FAILED:
        return f"{SYNC_FAILED}. The last quality alert sync did not finish, so this list may be out of date."
    return f"{NOT_RECORDED}: {names}. The next quality alert sync will confirm whether {names} is included."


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

    def _show(self, records):
        super()._show(records)
        state, names, failed = sync_state(self._data.sync, self.view.company)
        if state is None or (state == NOT_RECORDED and self.rows) or (not self.rows and self.view.narrows and self.total):
            return
        text = sync_text(state, names, failed)
        if self.rows:                                        # the list stays; the strip above it says what is missing or old
            self.notice.show_message("notice", " ".join(filter(None, (text, self.message.text()))))
            return
        self.notice.show_message("error" if state == SYNC_FAILED else "unsynced",
                                 f"{text} {self._empty_text()}" if state == SYNC_FAILED else text)
        if state == NOT_SYNCED:
            self.count_label.setText("")                     # no "0 records": nothing has been read yet
            self.updated.emit()

    def date_of(self, o):
        return o.stage_entry

    def sort_key(self, order):
        return {"newest": (lambda o: o.seconds_in_stage, False), "stage": (lambda o: o.stage.casefold(), False),
                "reference": (lambda o: o.alert, False)}[order]
