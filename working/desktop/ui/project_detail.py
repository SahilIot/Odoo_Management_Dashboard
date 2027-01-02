# One project: its pending tasks under their current stages, the longest time in a stage first.
from __future__ import annotations
from typing import Callable, Mapping
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget
from desktop.api.client import ApiClient
from desktop.api.errors import ApiError, SessionExpired
from desktop.api.project_models import ARCHIVED, NO_COMPANY, UNCONFIRMED, ProjectCard, ProjectDetail, StageGroup, TaskRow
from desktop.ui.components import Dropdown, IconTile, RefreshButton, SearchField, SkeletonTable
from desktop.ui.icons import draw_icon
from desktop.ui.record_table import BADGE, FIGURE, KIND_ROLE, LINK, MUTED, PAD, REFERENCE, STAMP, Cell, Column, RecordDelegate, RecordTable
from desktop.ui.shell import ElidedLabel
from desktop.ui.table_section import ANY, MessagePanel, as_of_text, default_opener, duration_text, ist_datetime
from desktop.ui.widgets import StatusChip, Themed
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]
GROUP = "group"
DATE_UNAVAILABLE, UNASSIGNED = "Date unavailable", "Unassigned"
COLUMNS = (Column("Task", 2.0, 230), Column("Type", 0, 94, fixed=True), Column("Subtask of", 0.9, 120, leaves=2), Column("Assigned To", 0.8, 118), Column("In stage since", 0, 116, fixed=True),
           Column("Days", 0, 70, fixed=True), Column("Status", 0, 158, fixed=True, leaves=1), Column("Open in Odoo", 0, 128, fixed=True))
LINK_COLUMN, ROOM_FOR_NOTE = len(COLUMNS) - 1, 600
SOURCES = {"created": "The task has never changed its stage, so this is when it was created.", "stage_change": "The date of the last stage change; Odoo's own stage times confirm it.",
           "source_history": "The latest stage change in the history of the task."}
REASONS = {"not_checked": "The history of this task has not been checked yet. This happens by itself with one of the next syncs.", "not_readable": "The history of this task could not be read.",
           "inconsistent": "The dates in Odoo contradict each other, so no age is shown.", "missing_data": "Odoo gave no usable times for this task."}
NOT_CONFIRMED = "Odoo did not return this task at the last check. It may have been deleted."
WARN_DONE = "This project is marked Done in Odoo, but {n} still pending."
WARN_ARCHIVED = "This project is archived in Odoo, but {n} still pending."
WARN_UNCONFIRMED = "Odoo did not return this project at the last check. It may have been deleted, or the sync account may no longer see it."
NOTE = ("A task is pending while its status in Odoo is neither Done nor Canceled, whatever its stage is called. Every task counts once, subtasks included. "
        "The days count from the moment the task entered its current stage. Without a reliable date none is shown.")
NOTHING_PENDING, NOTHING_FOUND = "This project has no pending tasks.", "No task matches this search or filter."

def tasks_text(n: int) -> str:
    return f"{n:,} task" + (" is" if n == 1 else "s are")

def warning_of(card: ProjectCard) -> str | None:
    if card.state == UNCONFIRMED:
        return WARN_UNCONFIRMED
    if card.pending and card.state == ARCHIVED:
        return WARN_ARCHIVED.format(n=tasks_text(card.pending))
    return WARN_DONE.format(n=tasks_text(card.pending)) if card.finished_with_pending else None

class _StageDelegate(RecordDelegate):
    def paint(self, p: QPainter, option, index) -> None:
        if index.data(KIND_ROLE) != GROUP:
            super().paint(p, option, index)
            return
        t, area = self._table.tokens, QRectF(option.rect)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(option.rect, QColor(str(t["accent_soft"])))
        p.setPen(QPen(QColor(str(t["divider"])), 1))
        p.drawLine(QPointF(area.left(), area.bottom() - 0.5), QPointF(area.right(), area.bottom() - 0.5))
        name, _, total = str(index.data(Qt.DisplayRole) or "").rpartition("\n")
        draw_icon(p, "chevron_right" if index.data(Qt.UserRole + 1) else "chevron_down", QRectF(area.left() + PAD, area.center().y() - 7, 14, 14), str(t["accent"]), 2.0)
        font = self._font(option.font, "font_subtitle", "weight_semibold")
        small = self._font(option.font, "font_caption", "weight_semibold")
        pill = QFontMetricsF(small).horizontalAdvance(total) + 18
        room = area.width() - 3 * PAD - 22 - pill
        label = QFontMetricsF(font).elidedText(name, Qt.ElideRight, room)
        p.setFont(font)
        p.setPen(QColor(str(t["text"])))
        p.drawText(QRectF(area.left() + PAD + 22, area.top(), room, area.height()), int(Qt.AlignVCenter | Qt.AlignLeft), label)
        box = QRectF(area.left() + PAD + 32 + QFontMetricsF(font).horizontalAdvance(label), area.center().y() - 11, pill, 22)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(str(t["surface"])))
        p.drawRoundedRect(box, 11, 11)
        p.setFont(small)
        p.setPen(QColor(str(t["accent"])))
        p.drawText(box, int(Qt.AlignCenter), total)
        p.restore()

class ProjectDetailView(QWidget, Themed):
    session_expired = Signal()
    back = Signal()
    refreshed = Signal()                                 # the reader pressed Refresh

    def __init__(self, tokens: Tokens, api: ApiClient | None, runner: TaskRunner | None, parent: QWidget | None = None, *, opener: Callable[[str], bool] = default_opener):
        super().__init__(parent)
        self._init_theme(tokens)
        self._api, self._runner, self._opener = api, runner, opener
        self.setObjectName("project_detail")
        self.project_id: int | None = None
        self.data: ProjectDetail | None = None
        self.lines: list[StageGroup | TaskRow] = []      # what each row of the table is
        self._folded: set[str] = set()
        self._generation = 0
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(10)
        self.back_button = QPushButton("← All projects")
        self.back_button.setObjectName("back_button")
        self.back_button.setAccessibleName("Back to all projects")
        self.back_button.setCursor(Qt.PointingHandCursor)
        self.back_button.clicked.connect(self.back)
        self.trail = self._label("breadcrumb")
        top.addWidget(self.back_button, 0)
        top.addWidget(self.trail, 1)
        col.addLayout(top)
        head = QHBoxLayout()
        head.setSpacing(14)
        self.icon = IconTile("project", "emerald", tokens, 44, 24)
        words = QVBoxLayout()
        words.setSpacing(2)
        line = QHBoxLayout()
        line.setSpacing(12)
        self.title_label = ElidedLabel("")
        self.title_label.setObjectName("page_title")
        self.title_label.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        self.count_pill = self._label("project_count")
        self.count_pill.setFixedHeight(22)
        line.addWidget(self.title_label, 0)
        line.addWidget(self.count_pill, 0, Qt.AlignVCenter)
        line.addStretch(1)
        self.facts_label = self._label("project_facts", True)
        words.addLayout(line)
        words.addWidget(self.facts_label)
        self.refresh_button = RefreshButton(tokens, "Refresh project")
        self.refresh_button.clicked.connect(self._refresh_clicked)
        head.addWidget(self.icon, 0, Qt.AlignVCenter)
        head.addLayout(words, 1)
        head.addWidget(self.refresh_button, 0, Qt.AlignVCenter)
        col.addLayout(head)
        self.warning = StatusChip("", "warning", tokens)
        self.warning.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self.warning.text_label.setWordWrap(True)
        self.warning.layout().setStretch(1, 1)
        self.warning.hide()
        col.addWidget(self.warning)
        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.search = SearchField(tokens, "Search task or person")
        self.search.setMaximumWidth(380)
        self.search.searched.connect(lambda _text: self._show())
        self.assigned = Dropdown(tokens, "Assigned To", ((ANY, "Assigned To: everybody"),))
        self.assigned.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.assigned.setMinimumContentsLength(20)
        self.assigned.view().setMinimumWidth(280)
        self.kind = Dropdown(tokens, "Tasks and subtasks", ((ANY, "Tasks and subtasks"), ("tasks", "Tasks only"), ("subtasks", "Subtasks only")))
        for box in (self.assigned, self.kind):
            box.currentIndexChanged.connect(lambda _i: self._show())
        bar.addWidget(self.search, 2)
        bar.addWidget(self.assigned, 0)
        bar.addWidget(self.kind, 0)
        bar.addStretch(1)
        col.addLayout(bar)
        self.card = QFrame()
        self.card.setObjectName("project_table_card")
        inner = QVBoxLayout(self.card)
        inner.setContentsMargins(1, 1, 1, 1)
        inner.setSpacing(0)
        self.notice = MessagePanel(tokens, "project_message")
        self.skeleton = SkeletonTable(tokens)
        self.table = RecordTable(tokens, COLUMNS, "project_table", "Pending tasks by stage")
        self.table.setItemDelegate(_StageDelegate(self.table))
        self.table.setMinimumHeight(110)
        self.table.cellClicked.connect(self._clicked)
        self.table.open_requested.connect(self._activated)
        self.footer = self._label("project_footer", True)
        for part, stretch in ((self.notice, 0), (self.skeleton, 1), (self.table, 1), (self.footer, 0)):
            inner.addWidget(part, stretch)
        col.addWidget(self.card, 1)
        self.note = self._label("project_note", True)
        self.note.setText(NOTE)
        col.addWidget(self.note)
        self.skeleton.stop()
        self._restyle()

    @staticmethod
    def _label(name: str, wrap: bool = False) -> QLabel:
        label = QLabel("")
        label.setObjectName(name)
        label.setTextFormat(Qt.PlainText)
        label.setWordWrap(wrap)
        return label

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.note.setVisible(self.height() >= ROOM_FOR_NOTE)     # in a low window the list needs the room

    # loading
    def show_project(self, card: ProjectCard) -> None:
        other = card.id != self.project_id
        self.project_id = card.id
        if other:
            self.data, self._folded = None, set()
            for box in (self.search, self.assigned, self.kind):
                box.blockSignals(True)
            self.search.clear()
            self._offer(())
            self.kind.setCurrentIndex(0)
            for box in (self.search, self.assigned, self.kind):
                box.blockSignals(False)
            self.table.setRowCount(0)
            self.table.hide()
            self.footer.hide()
            self.notice.clear()
            self.skeleton.start()
        self._head(card)
        self.reload()

    def reload(self, quiet: bool = False) -> None:
        if self._api is None or self._runner is None or self.project_id is None:
            return
        self._generation += 1
        generation, number = self._generation, self.project_id
        if not quiet:
            self.refresh_button.begin()
        self._runner.submit(lambda: self._api.get_project_tasks(number), lambda data: self._arrived(generation, data), lambda exc: self._failed(generation, exc, quiet))

    def invalidate(self) -> None:
        self._generation += 1
        self.refresh_button.finish(ok=False)

    def _refresh_clicked(self) -> None:
        if not self.refresh_button.busy:
            self.reload()
            self.refreshed.emit()

    def _arrived(self, generation: int, data: ProjectDetail) -> None:
        if generation != self._generation:
            return
        self.refresh_button.finish()
        self.skeleton.stop()
        self.data = data
        self._offer(sorted({t.assigned for s in data.stages for t in s.tasks if t.assigned}, key=str.casefold), any(t.assigned is None for s in data.stages for t in s.tasks))
        self._head(data.project)
        self._show(keep_place=True)

    def _failed(self, generation: int, exc: BaseException, quiet: bool) -> None:
        if generation != self._generation:
            return
        self.refresh_button.finish(ok=False)
        self.skeleton.stop()
        if isinstance(exc, SessionExpired):
            self.session_expired.emit()
        elif not (quiet and self.data is not None):      # a list that is on screen stays there when a reading in the background fails
            self.data = None
            self.table.hide()
            self.footer.hide()
            self.notice.show_message("error", "Error: " + (exc.message if isinstance(exc, ApiError) else "Something went wrong.") + " Use Refresh to try again.")

    # showing
    def _head(self, card: ProjectCard) -> None:
        self.title_label.setText(card.name)
        self.trail.setText(f"Project Stage Aging   ›   {card.company or NO_COMPANY}   ›   {card.name}")
        self.count_pill.setText(f"{card.pending:,} pending")
        facts = [f"Company: {card.company or NO_COMPANY}", f"Project stage in Odoo: {card.stage or 'none'}"]
        if card.internal:
            facts.append("Internal project of Odoo")
        if card.subtasks:
            facts.append(f"{card.subtasks:,} of them subtask" + ("" if card.subtasks == 1 else "s"))
        if card.undated:
            facts.append(f"{card.undated:,} without a date")
        self.facts_label.setText("  ·  ".join(facts))
        text = warning_of(card)
        self.warning.setVisible(text is not None)
        if text is not None:
            self.warning.set_state("warning", text)

    def _offer(self, names, nobody: bool = False) -> None:
        chosen = self.assigned.key
        wanted = [(ANY, "Assigned To: everybody"), *([("", UNASSIGNED)] if nobody else []), *((n, n) for n in names)]
        if chosen not in dict(wanted) and self.data is not None:
            wanted.append((chosen, chosen or UNASSIGNED))
        blocked = self.assigned.blockSignals(True)
        self.assigned.clear()
        for key, label in wanted:
            self.assigned.addItem(label, key)
        self.assigned.setCurrentIndex(max(0, self.assigned.findData(chosen)))
        self.assigned.blockSignals(blocked)

    @property
    def narrowed(self) -> bool:
        return bool(self.search.text().strip()) or self.assigned.key != ANY or self.kind.key != ANY

    def _fits(self, t: TaskRow) -> bool:
        text, who, kind = self.search.text().strip().casefold(), self.assigned.key, self.kind.key
        return ((not text or any(text in (x or "").casefold() for x in (t.name, t.assigned or UNASSIGNED, t.parent))) and (who == ANY or (t.assigned or "") == who)
                and (kind == ANY or t.subtask == (kind == "subtasks")))

    def _show(self, keep_place: bool = False) -> None:
        if self.data is None:
            return
        self.lines, rows, shown = [], [], 0
        for s in self.data.stages:
            tasks = [t for t in s.tasks if self._fits(t)]
            if not tasks:
                continue
            shown += len(tasks)
            self.lines.append(s)
            total = f"{len(tasks):,} of {s.total:,}" if len(tasks) != s.total else f"{s.total:,}"
            head = Cell(f"{s.name}\n{total}", GROUP, tip=f"{s.name}: {s.total:,} pending. Click to fold or unfold.").item()
            head.setData(Qt.UserRole + 1, s.key in self._folded)
            head.setData(Qt.AccessibleTextRole, f"{s.name}, {s.total} pending tasks")
            rows.append([head, *(Cell("") for _ in COLUMNS[1:])])
            if s.key not in self._folded:
                self.lines += tasks
                rows += [self._cells(t) for t in tasks]
        place = self.table.place() if keep_place else None
        self.table.clearSpans()
        self.table.set_rows(rows, to_top=not keep_place)
        for r, line in enumerate(self.lines):
            if isinstance(line, StageGroup):
                self.table.setSpan(r, 0, 1, len(COLUMNS))
        if place is not None:
            self.table.restore_place(*place)
        self.table.setVisible(bool(rows))
        if rows:
            self.notice.clear()
        else:
            self.notice.show_message("nothing", NOTHING_FOUND) if self.narrowed and self.data.project.pending else self.notice.show_message("empty", NOTHING_PENDING)
        total = self.data.project.pending
        self.footer.setText(f"Showing {shown:,} of {total:,} pending tasks" * self.narrowed + f"{total:,} pending tasks in {len(self.data.stages):,} stages" * (not self.narrowed)
                            + f"  ·  {as_of_text(self.data.status.as_of)}")
        self.footer.show()

    def _cells(self, t: TaskRow) -> list[Cell]:
        since = Cell(DATE_UNAVAILABLE, MUTED, tip=REASONS[t.reason]) if t.entered is None else Cell(ist_datetime(t.entered), STAMP, tip=f"{ist_datetime(t.entered)}\n{SOURCES[t.basis]}")
        days = Cell("—", MUTED, tip=REASONS[t.reason]) if t.seconds is None else Cell(f"{t.seconds // 86_400:,} d", FIGURE, tip=duration_text(t.seconds))
        name = Cell(t.name, REFERENCE) if t.confirmed else Cell(t.name, REFERENCE, tip=f"{t.name}\n{NOT_CONFIRMED}")
        status = Cell(t.state_label, BADGE, "info") if t.confirmed else Cell("Not confirmed", BADGE, "warning", tip=NOT_CONFIRMED)
        return [name, Cell("Subtask", BADGE, "neutral", tip=f"Subtask of: {t.parent}") if t.subtask else Cell("Task", MUTED), Cell(t.parent or "—", MUTED), Cell(t.assigned or UNASSIGNED, MUTED if t.assigned is None else "text"),
                since, days, status, Cell("Open in Odoo", LINK, tip="Opens this task in the web browser") if t.link else Cell("—", MUTED, tip="No link is available")]

    # acting
    def _clicked(self, row: int, column: int) -> None:
        if isinstance(self.lines[row], StageGroup):
            self._fold(row)
        elif column == LINK_COLUMN:
            self.open_row(row)

    def _activated(self, row: int) -> None:
        self._fold(row) if isinstance(self.lines[row], StageGroup) else self.open_row(row)

    def _fold(self, row: int) -> None:
        self._folded ^= {self.lines[row].key}
        self._show(keep_place=True)

    def open_row(self, row: int) -> bool:
        line = self.lines[row]
        return isinstance(line, TaskRow) and line.link is not None and bool(self._opener(line.link))

    def _restyle(self) -> None:
        t = self.tokens
        css = lambda colour, size, weight="weight_regular": f"color: {t[colour]}; font-size: {t[size]}pt; font-weight: {t[weight]}; background: transparent;"
        self.icon.set_tokens(t)
        self.card.setStyleSheet(f"QFrame#project_table_card {{ background: {t['surface']}; border: {t['border_width']}px solid {t['border']}; border-radius: {t['radius_lg']}px; }}")
        self.count_pill.setStyleSheet(f"color: {t['accent']}; background: {t['accent_soft']}; border-radius: 11px; padding: 0 11px; font-size: {t['font_caption']}pt; font-weight: {t['weight_semibold']};")
        for label, look in ((self.facts_label, css("text_secondary", "font_body")), (self.trail, css("text_muted", "font_caption")), (self.note, css("text_muted", "font_caption"))):
            label.setStyleSheet(look)
        self.footer.setStyleSheet(css("text_secondary", "font_caption") + f" padding: 12px 16px; border-top: {t['border_width']}px solid {t['border']};")
        self.back_button.setStyleSheet(f"QPushButton {{ background: transparent; color: {t['accent']}; border: {t['border_width']}px solid transparent; padding: 0 {t['space_2']}px; font-weight: {t['weight_semibold']}; }} "
                                       f"QPushButton:hover {{ background: {t['accent_soft']}; }} QPushButton:focus {{ border: {t['focus_width']}px solid {t['focus']}; }}")
