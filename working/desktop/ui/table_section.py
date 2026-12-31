
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QFont
from PySide6.QtWidgets import (QBoxLayout, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QTableWidgetItem, QVBoxLayout, QWidget)

from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.api.purchase_models import LINK_UNAVAILABLE_TEXT, RECEIPT_MODEL, validate_record_link
from desktop.ui.components import RefreshButton, SkeletonTable
from desktop.ui.formatting import IST, parse_utc, stamp_ist
from desktop.ui.record_table import KIND_ROLE, LINK, MUTED, Cell, Column, RecordTable
from desktop.ui.widgets import Themed, _IconLabel
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]
DASH = "—"
LINK_COLUMN_WIDTH = 126
OPEN_TEXT = "Open in Odoo"
LINK_HINT = "Open this receipt in the source system."
NOT_CONNECTED_TEXT = "This section is not connected to the service."
NO_BASE_TEXT = "Open in Odoo links are off: the web address of the source system is not configured on the service. Set it there and restart the service."
NOTHING_FOUND_TEXT = "No record matches this search or filter."
INCOMPLETE_TEXT = "The list is too long to search completely; only the first {count:,} records were searched."
FETCH_SIZE, MAX_FETCHES = 100, 50
ANY, SERVICE_ORDER = "any", "service"
COMPANY_OPTIONS = ((ANY, "All companies"), ("NEM", "NEM"), ("NEI", "NEI"))
NO_COMPANY_TEXT = "No {company} record is listed in this section. Choose All companies to see every record."
RECENT_DATES = ((ANY, "Any date"), ("7", "Last 7 days"), ("30", "Last 30 days"), ("older", "Older than 30 days"))

def default_opener(url: str) -> bool:
    return QDesktopServices.openUrl(QUrl(url))

def as_of_text(as_of: str | None) -> str:
    if not as_of:
        return "Never synchronised"
    shown = stamp_ist(as_of)                             # the same clock as every other time on the page
    return "Cached data (time unreadable)" if shown is None else f"Cached data as of {shown}"

def ist_datetime(iso_utc: str | None) -> str:
    moment = parse_utc(iso_utc)
    return DASH if moment is None else (moment + IST).strftime("%Y-%m-%d %H:%M") + " IST"

def duration_text(seconds: int) -> str:
    minutes = max(0, int(seconds)) // 60
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    return f"{days} d {hours} h" if days else f"{hours} h {mins} m"

def link_item(text: str, record_id: int, tokens: Tokens) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
    font = QFont(item.font())
    font.setUnderline(True)
    item.setFont(font)
    item.setForeground(QBrush(QColor(str(tokens["accent"]))))
    item.setData(Qt.UserRole, int(record_id))
    item.setData(KIND_ROLE, LINK)
    item.setToolTip(LINK_HINT)
    return item

def order_id_at(table, row: int, column: int = 0) -> int | None:
    item = table.item(row, column)
    value = item.data(Qt.UserRole) if item is not None else None
    return value if type(value) is int and value > 0 else None

@dataclass(frozen=True)
class View:
    text: str = ""
    status: str = ANY
    dates: str = ANY
    order: str = SERVICE_ORDER
    company: str = ANY                                  # asked of the service, which filters, counts and pages by it
    vendor: str = ANY
    group: str = ANY                                    # likewise: which of a section's separate lists (ANY is the usual one)

    @property
    def narrows(self) -> bool:
        return bool(self.text) or self.status != ANY or self.dates != ANY or self.vendor != ANY

    @property
    def active(self) -> bool:
        return self.narrows or self.order != SERVICE_ORDER

class MessagePanel(QFrame, Themed):
    KINDS = {"notice": ("info", "info"), "error": ("warning", "overdue"), "empty": ("success", "normal"), "nothing": ("search", "neutral"),
             "unsynced": ("info", "info")}

    def __init__(self, tokens: Tokens, name: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("message_panel")
        self._kind = "notice"
        self._row = QBoxLayout(QBoxLayout.LeftToRight, self)
        self.icon = _IconLabel("info", "info", 20, tokens)
        self.label = QLabel("")
        self.label.setObjectName(name)
        self.label.setTextFormat(Qt.PlainText)
        self.label.setWordWrap(True)
        self._row.addWidget(self.icon)
        self._row.addWidget(self.label, 1)
        self.clear()

    @property
    def fills(self) -> bool:
        return self._kind != "notice"

    def show_message(self, kind: str, text: str) -> None:
        self._kind = kind
        self.icon.set_icon(*self.KINDS[kind])
        self.label.setText(text)
        self._row.setDirection(QBoxLayout.TopToBottom if self.fills else QBoxLayout.LeftToRight)
        self._row.setContentsMargins(*((24, 72, 24, 72) if self.fills else (16, 10, 16, 10)))
        self._row.setSpacing(12 if self.fills else 10)
        self._row.setAlignment(self.icon, Qt.AlignHCenter | Qt.AlignBottom if self.fills else Qt.AlignTop)
        self.label.setAlignment(Qt.AlignHCenter | Qt.AlignTop if self.fills else Qt.AlignLeft | Qt.AlignVCenter)
        self._row.setStretch(0, 1 if self.fills else 0)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding if self.fills else QSizePolicy.Maximum)
        self._restyle()
        self.label.show()
        self.show()

    def clear(self) -> None:
        self.label.hide()
        self.hide()

    def _restyle(self) -> None:
        t = self.tokens
        role = self.KINDS[self._kind][1]
        ground = f"background: {t[role + '_soft']}; border: none; border-bottom: {t['border_width']}px solid {t['border']};" if not self.fills \
            else f"background: {t['surface']}; border: none;"
        self.setStyleSheet(f"QFrame#message_panel {{ {ground} border-top-left-radius: {t['radius_lg']}px; border-top-right-radius: {t['radius_lg']}px; }}")
        self.label.setStyleSheet(f"color: {t['text'] if not self.fills else t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;")

class TableSection(QWidget, Themed):
    session_expired = Signal()
    updated = Signal()                                   # the total or the visible rows changed (also after a failure)
    OBJECT_NAME = ""
    NAME = ""                                            # prefix of the object names of the parts
    HEADING = ""
    DESCRIPTION = ""                                     # accessible name of the list and its table
    REFRESH_NAME = "Refresh"
    COLUMNS: tuple[Column, ...] = ()
    EMPTY_TEXT = ""
    TRUNCATED_TEXT = "The cache holds only the first part of the receipts, so some may be missing."
    NOTE: str | None = None
    LINK_MODEL = RECEIPT_MODEL
    SEARCH_HINT = "Search reference, order or supplier"
    COMPANIES: tuple[tuple[str, str], ...] = COMPANY_OPTIONS                 # a section of one company offers only that one
    STATUS_FILTER: tuple[str, tuple[tuple[str, str], ...]] | None = None     # (name, options); each option key is what ``status_of`` returns
    VENDOR_FILTER: str | None = None                                         # its name; the options come from ``vendor_options``
    GROUP_FILTER: tuple[str, tuple[tuple[str, str], ...]] | None = None      # (name, options); answered by the service, see View.group
    DATE_FILTER: tuple[str, tuple[tuple[str, str], ...]] | None = None
    ORDERS: tuple[tuple[str, str], ...] = ()                                 # the first one is the service's own order

    def __init__(self, tokens: Tokens, api: ApiClient | None = None, runner: TaskRunner | None = None, parent: QWidget | None = None,
                 *, opener: Callable[[str], bool] = default_opener):
        super().__init__(parent)
        self._init_theme(tokens)
        self._api, self._runner, self._opener = api, runner, opener
        self.setObjectName(self.OBJECT_NAME)
        self.setAccessibleName(self.DESCRIPTION)
        self.open_column = len(self.COLUMNS) - 1
        self.loaded = False
        self.loading = False
        self.requests_started = 0
        self.page = 1
        self.pages = 1
        self.total = 0
        self.shown_total = 0                             # records left after searching and filtering (equal to total without one)
        self.rows: tuple = ()
        self.link_base: str | None = None
        self.view = View()
        self._everything: tuple | None = None            # every record of the list, once it has been read completely
        self._complete = True
        self._data: Any = None
        self._generation = 0
        self._quiet = False                              # a background refresh is under way; the reader never waits for it
        self._keep_place = False
        self._again = False                              # newer data arrived while a request was running
        self.outdated = False
        self._build(tokens)
        self._restyle()
        if api is None or runner is None:
            self.count_label.setText(NOT_CONNECTED_TEXT)
            self.refresh_button.setEnabled(False)

    def _build(self, tokens: Tokens) -> None:
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(10)
        self.heading_row = QWidget()
        top = QHBoxLayout(self.heading_row)
        top.setContentsMargins(0, 0, 0, 0)
        self.heading = self._label(f"{self.NAME}_heading", self.HEADING)
        self.refresh_button = RefreshButton(tokens, self.REFRESH_NAME)
        self.refresh_button.clicked.connect(self.reload)
        top.addWidget(self.heading, 1)
        top.addWidget(self.refresh_button, 0, Qt.AlignVCenter)
        col.addWidget(self.heading_row)

        self.card = QFrame()
        self.card.setObjectName("table_card")
        body = QVBoxLayout(self.card)
        body.setContentsMargins(1, 1, 1, 1)
        body.setSpacing(0)
        self.notice = MessagePanel(tokens, f"{self.NAME}_message")
        self.message = self.notice.label
        self.skeleton = SkeletonTable(tokens)
        self.skeleton.hide()
        self.table = RecordTable(tokens, self.COLUMNS, f"{self.NAME}_table", self.DESCRIPTION)
        self.table.cellClicked.connect(self._cell_clicked)
        self.table.open_requested.connect(self.open_row)
        body.addWidget(self.notice)
        body.addWidget(self.skeleton, 1)
        body.addWidget(self.table, 1)
        self.footer = QFrame()
        self.footer.setObjectName("table_footer")
        self.footer.setMinimumHeight(48)
        foot = QHBoxLayout(self.footer)
        foot.setContentsMargins(16, 8, 12, 8)
        foot.setSpacing(12)
        self.count_label = self._label(f"{self.NAME}_count")
        self.count_label.setWordWrap(True)
        self.paging = QWidget()
        paging = QHBoxLayout(self.paging)
        paging.setContentsMargins(0, 0, 0, 0)
        paging.setSpacing(8)
        self.page_label = self._label(f"{self.NAME}_page")
        self.prev_button, self.next_button = QPushButton("Previous"), QPushButton("Next")
        self.prev_button.clicked.connect(lambda: self._go(self.page - 1))
        self.next_button.clicked.connect(lambda: self._go(self.page + 1))
        for widget in (self.page_label, self.prev_button, self.next_button):
            paging.addWidget(widget)
        self.paging.hide()                               # shown only when there is more than one page
        foot.addWidget(self.count_label, 1)
        foot.addWidget(self.paging, 0)
        body.addWidget(self.footer)
        col.addWidget(self.card, 1)
        self.note: QLabel | None = None
        if self.NOTE:
            row = QHBoxLayout()
            row.setContentsMargins(4, 0, 4, 0)
            row.setSpacing(8)
            self.note = self._label(f"{self.NAME}_note", self.NOTE)
            self.note.setWordWrap(True)
            row.addWidget(_IconLabel("info", "text_muted", 15, tokens), 0, Qt.AlignTop)
            row.addWidget(self.note, 1)
            col.addLayout(row)

    @staticmethod
    def _label(name: str, text: str = "") -> QLabel:
        label = QLabel(text)
        label.setObjectName(name)
        label.setTextFormat(Qt.PlainText)
        return label

    # what a subclass provides 
    def fetch(self, page: int, page_size: int, company: str | None) -> Any:                         # runs on a worker thread
        raise NotImplementedError

    def page_size(self) -> int:
        raise NotImplementedError

    def cells(self, record: Any) -> Sequence[Cell]:                            # every column except the link
        raise NotImplementedError

    def count_text(self, data: Any) -> str:
        raise NotImplementedError

    def status_of(self, record: Any) -> str:
        return ANY

    def vendor_of(self, record: Any) -> str:
        return ANY

    def vendor_options(self) -> tuple[tuple[str, str], ...] | None:            # (key, name) of every vendor in the list; None: not known at the moment
        return None

    def date_of(self, record: Any) -> str | None:
        return None

    def sort_key(self, order: str) -> tuple[Callable[[Any], Any], bool]:       # (key, descending)
        raise NotImplementedError

    #  page interface 
    @property
    def connected(self) -> bool:
        return self._api is not None and self._runner is not None

    def ensure_loaded(self) -> None:
        if self.connected and not self.loaded and not self.loading and self.requests_started == 0:
            self.reload()
        elif self.outdated:
            self.refresh_quietly()

    def invalidate(self) -> None:
        self._generation += 1
        self._again = self.outdated = False
        self.loading = False
        self.skeleton.stop()
        self.refresh_button.finish(ok=False)
        if self.connected:
            self.refresh_button.setEnabled(True)

    def reload(self) -> None:
        if self.connected:
            self.page = 1
            self._everything = None
            self._request()

    # background refresh
    def mark_outdated(self) -> None:                     # not on screen: it is read again when it is opened
        self.outdated = self.requests_started > 0

    def refresh_quietly(self) -> None:
        if not self.connected or self.requests_started == 0:
            return
        if self.loading or self._quiet:
            self._again = True
            return
        self._quiet, self._again, self.outdated = True, False, False
        self._submit(self._quiet_ok, self._quiet_failed)

    def _quiet_ok(self, asked: tuple, data: Any, everything: tuple | None, complete: bool) -> None:
        self._quiet = False
        if asked[0] == self._generation:
            if asked[1:] != (self.view, self.page):      # the reader searched or turned the page meanwhile
                self._again = True
            elif not data.items and data.total and self.page > data.pages:      # the page in view no longer exists
                self.page, self._again = max(1, data.pages), True
            else:
                self.loaded = True
                self._accept(data, everything, complete, keep_place=True)
        self._repeat()

    def _quiet_failed(self, asked: tuple, exc: BaseException) -> None:
        self._quiet = False
        if asked[0] == self._generation:
            if isinstance(exc, SessionExpired):
                self.session_expired.emit()
                return
            self.outdated = True                         # the rows stay on screen and are read again at the next occasion
        self._repeat()

    def _repeat(self) -> None:
        if self._again and not self.loading:
            self.refresh_quietly()

    def apply_view(self, view: View) -> None:
        if view == self.view or not self.connected:
            return
        changed_list = view.company != self.view.company or view.group != self.view.group
        self.view, self.page = view, 1
        if changed_list:                                 # the records held belong to the previous company or list choice
            self._everything = None
            self.table.setRowCount(0)
        if self._everything is not None and not self.loading:
            self._show_view()
        else:
            self._request()

    # requests 
    def _request(self) -> None:
        self._generation += 1
        self.loading = True
        self.outdated = self._again = False
        self.requests_started += 1
        self.refresh_button.setEnabled(False)
        self.refresh_button.begin()
        if self.table.rowCount() == 0:
            self.notice.clear()
            self.table.hide()
            self.skeleton.start()
        self._submit(self._ok, self._failed)

    def _submit(self, done: Callable, failed: Callable) -> None:
        page, size, everything = self.page, self.page_size(), self.view.active
        company = None if self.view.company == ANY else self.view.company
        asked = (self._generation, self.view, self.page)
        self._runner.submit((lambda: self._fetch_everything(company)) if everything else lambda: (self.fetch(page, size, company), None, True),
                            lambda result: done(asked, *result), lambda exc: failed(asked, exc))

    def _fetch_everything(self, company: str | None) -> tuple[Any, tuple, bool]:
      
        first = data = self.fetch(1, FETCH_SIZE, company)
        found = {record.id: record for record in first.items}
        page = 1
        while page < data.pages and page < MAX_FETCHES:
            page += 1
            data = self.fetch(page, FETCH_SIZE, company)
            for record in data.items:
                found.setdefault(record.id, record)
        return first, tuple(found.values()), page >= data.pages

    def _finish(self, ok: bool) -> None:
        self.loading = False
        self.loaded = True
        self.refresh_button.setEnabled(True)
        self.refresh_button.finish(ok)
        self.skeleton.stop()

    def _ok(self, asked: tuple, data: Any, everything: tuple | None, complete: bool) -> None:
        if asked[0] != self._generation:
            return
        self._finish(True)
        self._accept(data, everything, complete)
        self._repeat()

    def _accept(self, data: Any, everything: tuple | None, complete: bool, keep_place: bool = False) -> None:
        self._keep_place = keep_place
        self._data, self.total, self.link_base, self._complete = data, data.total, data.link.base, complete
        if everything is None and data.pages <= 1:
            everything = data.items                      # one page is the whole list, so a search needs no further request
        self._everything = everything
        if self.view.active:
            self._show_view()
            return
        self.pages = max(1, data.pages)
        self.page = min(max(1, data.page), self.pages)
        self.shown_total = data.total
        self._show(data.items)

    def _failed(self, asked: tuple, exc: BaseException) -> None:
        if asked[0] != self._generation:
            return
        self._finish(False)
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
            return
        self.rows, self.total, self.shown_total, self._everything, self._data = (), 0, 0, None, None
        self.table.setRowCount(0)
        self.table.hide()
        self.count_label.setText("")
        self.footer.hide()
        self.notice.show_message("error", "Error: " + (exc.message if isinstance(exc, ApiError) else "Something went wrong.") + " Use Refresh to try again.")
        self.paging.hide()
        self.updated.emit()
        self._repeat()

    # showing records 
    def _date_matches(self, iso: str | None, now: datetime) -> bool:
        moment = parse_utc(iso)
        if moment is None:
            return False
        days = (now + IST).date() - (moment + IST).date()
        wanted = self.view.dates
        if wanted == "past":
            return days.days > 0
        if wanted == "ahead":
            return days.days <= 0
        return days.days > 30 if wanted == "older" else 0 <= days.days <= int(wanted)

    def _matching(self) -> list:
        view, found = self.view, list(self._everything or ())
        if view.text:
            words = view.text.casefold().split()
            found = [r for r in found if all(w in " ".join(c.text for c in self.cells(r)).casefold() for w in words)]
        if view.status != ANY:
            found = [r for r in found if self.status_of(r) == view.status]
        if view.vendor != ANY:
            found = [r for r in found if self.vendor_of(r) == view.vendor]
        if view.dates != ANY:
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            found = [r for r in found if self._date_matches(self.date_of(r), now)]
        if view.order != SERVICE_ORDER:
            key, descending = self.sort_key(view.order)
            known = [r for r in found if key(r) is not None]                   # records without the value always come last
            found = sorted(known, key=key, reverse=descending) + [r for r in found if key(r) is None]
        return found

    def _show_view(self) -> None:
        found, size = self._matching(), self.page_size()
        self.shown_total = len(found) if self.view.narrows else self.total
        self.pages = max(1, -(-len(found) // size))
        self.page = min(max(1, self.page), self.pages)
        self._show(tuple(found[(self.page - 1) * size:self.page * size]))

    def _show(self, records: Sequence[Any]) -> None:
        data = self._data
        keep, self._keep_place = self._keep_place, False
        before, place = self.rows, self.table.place() if keep else None
        self.rows = tuple(records)
        self.table.set_rows([[*self.cells(o), self._link_cell(o)] for o in self.rows], to_top=not keep)
        self.table.setVisible(bool(self.rows))
        if place is not None:                            # the same records stay selected and at the top, wherever they are listed now
            where = {o.id: i for i, o in enumerate(self.rows)}
            chosen, first = (where.get(before[i].id, -1) if 0 <= i < len(before) else -1 for i in place[:2])
            self.table.restore_place(chosen, first if first >= 0 else min(place[1], len(self.rows) - 1), place[2])
        self.footer.show()
        prefix = f"Showing {self.shown_total:,} of {self.total:,}  ·  " if self.view.narrows else ""
        if self.view.company != ANY:
            prefix = f"{self.view.company} only  ·  " + prefix
        self.count_label.setText(prefix + self.count_text(data) + (f"  ·  {as_of_text(data.as_of)}" if data.as_of else ""))
        if not self.rows:
            self.notice.show_message("nothing", NOTHING_FOUND_TEXT) if self.view.narrows and self.total else self.notice.show_message("empty", self._empty_text())
        elif self.link_base is None:
            self.notice.show_message("notice", NO_BASE_TEXT)                   # say why no row has a link, instead of showing nothing
        elif self.view.active and not self._complete:
            self.notice.show_message("notice", INCOMPLETE_TEXT.format(count=len(self._everything or ())))
        elif getattr(data, "truncated", False):
            self.notice.show_message("notice", self.TRUNCATED_TEXT)
        else:
            self.notice.clear()
        self.paging.setVisible(self.pages > 1)
        self.page_label.setText(f"Page {self.page:,} of {self.pages:,}")
        self.prev_button.setEnabled(self.page > 1)
        self.next_button.setEnabled(self.page < self.pages)
        self.updated.emit()

    def _empty_text(self) -> str:
        company = self.view.company
        return self.EMPTY_TEXT if company == ANY else NO_COMPANY_TEXT.format(company=company)

    def _link_cell(self, record: Any) -> Cell | QTableWidgetItem:
        if record.link is not None:
            return link_item(OPEN_TEXT, record.id, self.tokens)
        return Cell("Link off", MUTED, tip=NO_BASE_TEXT if self.link_base is None else LINK_UNAVAILABLE_TEXT)

    # the link 
    def _cell_clicked(self, row: int, column: int) -> None:
        if column == self.open_column:
            self.open_row(row)

    def open_row(self, row: int) -> bool:
        record_id = order_id_at(self.table, row, self.open_column)
        match = next((o for o in self.rows if o.id == record_id), None) if record_id is not None else None
        if match is None or match.link is None:
            return False
        checked = validate_record_link(match.link, match.id, self.link_base, self.LINK_MODEL)
        return bool(self._opener(checked)) if checked is not None else False

    # paging 
    def _go(self, page: int) -> None:
        if not (1 <= page <= self.pages and page != self.page and self.connected) or self.loading:
            return
        self.page = page
        if self.view.active and self._everything is not None:
            self._show_view()
        else:
            self._request()

    def _restyle(self) -> None:
        t = self.tokens
        self.card.setStyleSheet(
            f"QFrame#table_card {{ background: {t['surface']}; border: {t['border_width']}px solid {t['border']}; border-radius: {t['radius_lg']}px; }} "
            f"QFrame#table_footer {{ background: transparent; border: none; border-top: {t['border_width']}px solid {t['border']}; }}")
        self.heading.setStyleSheet(f"color: {t['text']}; font-size: {t['font_subtitle']}pt; font-weight: {t['weight_semibold']}; background: transparent;")
        for label in (self.count_label, self.page_label):
            label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_caption']}pt; background: transparent;")
        if self.note is not None:
            self.note.setStyleSheet(f"color: {t['text_muted']}; font-size: {t['font_caption']}pt; background: transparent;")
