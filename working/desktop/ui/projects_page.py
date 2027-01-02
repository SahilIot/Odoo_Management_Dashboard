# Project Stage Aging: the projects of every company with their pending tasks; a click opens the tasks of one project by stage.
from __future__ import annotations
from typing import Mapping
from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget
from desktop.api.client import ApiClient
from desktop.api.project_models import ARCHIVED, FAILED, NOT_SET_UP, NOT_SYNCED, UNCONFIRMED, CompanyGroup, ProjectCard, ProjectOverview
from desktop.ui.components import CrossFade, Dropdown, IconTile, RefreshButton, SearchField, mix
from desktop.ui.project_detail import ProjectDetailView, warning_of
from desktop.ui.project_feed import ProjectFeed
from desktop.ui.responsive import CONTENT_MAX_WIDTH, PAGE_PADDING
from desktop.ui.shell import ElidedLabel
from desktop.ui.table_section import ANY, MessagePanel, as_of_text
from desktop.ui.widgets import StatusChip, Themed
from desktop.workers import TaskRunner

Tokens = Mapping[str, object]
TITLE = "Project Stage Aging"
CACHED = "Pending tasks of every project and how long they have been in their current stage. From the last synchronisation, not a live Odoo query."
SUBTASKS = "Pending task counts include subtasks, including subtasks not displayed in Odoo's standard project overview."
DONE_WARNING, ARCHIVED_WARNING, UNCONFIRMED_WARNING = "Marked Done", "Archived", "Not confirmed"
NOTHING_FOUND, NOTHING_THERE = "No project matches this search or filter.", "No projects have been read yet."
COLUMNS_FROM = ((1400, 5), (1080, 4), (800, 3), (540, 2), (0, 1))
TILE_HEIGHT = 128
INTERNAL, INTERNAL_TIP = "Internal", "An internal project of Odoo (time sheets). Odoo leaves it out of its own project list"

def plural(n: int, one: str, many: str) -> str:
    return f"{n:,} {one if n == 1 else many}"

def warning_word(card: ProjectCard) -> str | None:
    if card.state == UNCONFIRMED:
        return UNCONFIRMED_WARNING
    if card.pending and card.state == ARCHIVED:
        return ARCHIVED_WARNING
    return DONE_WARNING if card.finished_with_pending else None

class ProjectTile(QPushButton, Themed):
    def __init__(self, card: ProjectCard, tokens: Tokens, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.card = card
        self.setObjectName("project_tile")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(TILE_HEIGHT)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        col = QVBoxLayout(self)
        col.setContentsMargins(14, 12, 14, 12)
        col.setSpacing(0)
        self.name_label = ElidedLabel(card.name)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.count_label, self.unit_label = QLabel(f"{card.pending:,}"), QLabel("pending")
        self.unit_label.setContentsMargins(0, 0, 0, 4)
        row.addWidget(self.count_label, 0, Qt.AlignBottom)
        row.addWidget(self.unit_label, 0, Qt.AlignBottom)
        row.addStretch(1)
        word = warning_word(card)
        self.chip = StatusChip(word or "", "warning", tokens)
        self.chip.setVisible(word is not None)
        row.addWidget(self.chip, 0, Qt.AlignVCenter)
        facts = [f"longest {card.oldest_seconds // 86_400:,} d"] if card.oldest_seconds is not None else []
        facts += [plural(card.subtasks, "subtask", "subtasks")] if card.subtasks else []
        facts += [f"{card.undated:,} without date"] if card.undated else []
        words = facts if card.pending else ["Nothing pending"]
        self.facts_label = ElidedLabel(" · ".join([INTERNAL, *words] if card.internal else words))
        col.addWidget(self.name_label)
        col.addStretch(1)
        col.addLayout(row)
        col.addStretch(1)
        col.addWidget(self.facts_label)
        for label in (self.name_label, self.count_label, self.unit_label, self.facts_label, self.chip):
            if isinstance(label, QLabel):
                label.setTextFormat(Qt.PlainText)
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
        said = ". ".join(x for x in (INTERNAL_TIP if card.internal else "", f"{card.pending} pending tasks", ", ".join(facts), warning_of(card)) if x)
        self.setAccessibleName(card.name)
        self.setAccessibleDescription(said)
        self.setToolTip(f"{card.name}\n{said}")
        self._restyle()

    def enterEvent(self, event) -> None:  # noqa: N802
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802
        super().leaveEvent(event)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        t, near = self.tokens, self.underMouse() or self.hasFocus()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        radius = int(t["radius_lg"])
        p.setPen(QPen(mix(t["border"], t["emerald_border"], 1.0 if near else 0.0), 1))
        p.setBrush(QColor(str(t["surface_alt" if self.isDown() or not self.card.pending else "surface"])))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        if self.hasFocus() and (self.window().testAttribute(Qt.WA_KeyboardFocusChange) or not self.underMouse()):
            p.setPen(QPen(QColor(str(t["focus"])), int(t["focus_width"])))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), radius, radius)
        p.end()

    def _restyle(self) -> None:
        t = self.tokens
        self.setStyleSheet(f"QPushButton#project_tile {{ border: none; padding: 0; min-height: {TILE_HEIGHT}px; max-height: {TILE_HEIGHT}px; }}")
        css = lambda role, size, weight: f"color: {t[role]}; font-size: {t[size]}pt; font-weight: {t[weight]}; background: transparent;"
        alive = self.card.pending > 0
        self.name_label.setStyleSheet(css("text" if alive else "text_secondary", "font_body", "weight_semibold"))
        self.count_label.setStyleSheet(css("text" if alive else "text_muted", "font_kpi", "weight_bold"))
        self.unit_label.setStyleSheet(css("text_muted", "font_caption", "weight_regular"))
        self.facts_label.setStyleSheet(css("text_secondary" if alive else "text_muted", "font_caption", "weight_regular"))

class CompanyBlock(QWidget, Themed):
    chosen = Signal(object)                              # ProjectCard

    def __init__(self, group: CompanyGroup, cards: list[ProjectCard], tokens: Tokens, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.key = group.key
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(10)
        self.title_label, self.facts_label = QLabel(group.name), QLabel()
        shown = "" if len(cards) == group.projects else f"Showing {len(cards):,} of "
        self.facts_label.setText(f"{shown}{plural(group.projects, 'project', 'projects')}  ·  {plural(group.pending, 'pending task', 'pending tasks')}")
        for label in (self.title_label, self.facts_label):
            label.setTextFormat(Qt.PlainText)
        line = QHBoxLayout()
        line.setSpacing(12)
        line.addWidget(self.title_label, 0, Qt.AlignBottom)
        line.addWidget(self.facts_label, 0, Qt.AlignBottom)
        line.addStretch(1)
        col.addLayout(line)
        self.grid = QGridLayout()
        self.grid.setSpacing(12)
        col.addLayout(self.grid)
        self.tiles = [ProjectTile(c, tokens) for c in cards]
        for tile in self.tiles:
            tile.clicked.connect(lambda _=False, card=tile.card: self.chosen.emit(card))
        self._columns, self._fillers = 0, []
        self._restyle()

    def lay_out(self, columns: int) -> None:
        if columns == self._columns:
            return
        self._columns = columns
        while len(self._fillers) < columns - 1:                  # an empty cell keeps its width, so the tiles of all companies line up
            self._fillers.append(QWidget())
        for i, filler in enumerate(self._fillers):
            self.grid.addWidget(filler, 0, len(self.tiles) + i) if len(self.tiles) + i < columns else self.grid.removeWidget(filler)
            filler.setVisible(len(self.tiles) + i < columns)
        for i, tile in enumerate(self.tiles):
            self.grid.addWidget(tile, i // columns, i % columns)
        for c in range(COLUMNS_FROM[0][1]):
            self.grid.setColumnStretch(c, 1 if c < columns else 0)

    def _restyle(self) -> None:
        t = self.tokens
        self.title_label.setStyleSheet(f"color: {t['text']}; font-size: {t['font_subtitle']}pt; font-weight: {t['weight_bold']}; background: transparent;")
        self.facts_label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; background: transparent;")

class ProjectsPage(QWidget, Themed):
    session_expired = Signal()
    sync_requested = Signal()                            # a Refresh button was pressed; what follows depends on the rights of the user

    def __init__(self, tokens: Tokens, api: ApiClient | None, runner: TaskRunner | None, feed: ProjectFeed, parent: QWidget | None = None):
        super().__init__(parent)
        self._init_theme(tokens)
        self.setObjectName("projects_page")
        self._feed = feed
        self.blocks: list[CompanyBlock] = []
        self._columns = 4
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack)
        self._build_list(tokens)
        self.detail = ProjectDetailView(tokens, api, runner)
        host = QWidget()
        wrap = QHBoxLayout(host)
        wrap.setContentsMargins(PAGE_PADDING, 12, PAGE_PADDING, 16)
        self.detail.setMaximumWidth(CONTENT_MAX_WIDTH)
        wrap.addStretch(1)
        wrap.addWidget(self.detail, 100)
        wrap.addStretch(1)
        self.stack.addWidget(host)
        self.detail.back.connect(self.show_list)
        self.detail.session_expired.connect(self.session_expired)
        self.detail.refreshed.connect(self._ask)
        feed.changed.connect(self._arrived)
        feed.failed.connect(self._failed)
        self._restyle()
        if feed.overview is not None:
            self._arrived(feed.overview)

    def _build_list(self, tokens: Tokens) -> None:
        self.scroll = QScrollArea()
        self.scroll.setObjectName("projects_scroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        canvas = QWidget()
        canvas.setObjectName("projects_canvas")
        wrap = QHBoxLayout(canvas)
        wrap.setContentsMargins(PAGE_PADDING, 22, PAGE_PADDING, 28)
        content = QWidget()
        content.setObjectName("projects_content")
        content.setMaximumWidth(CONTENT_MAX_WIDTH)
        wrap.addStretch(1)
        wrap.addWidget(content, 100)
        wrap.addStretch(1)
        self.col = QVBoxLayout(content)
        self.col.setContentsMargins(0, 0, 0, 0)
        self.col.setSpacing(18)
        head = QHBoxLayout()
        head.setSpacing(14)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.title_label, self.facts_label, self.note_label, self.subtasks_label, self.templates_label = (
            self._label(n) for n in ("page_title", "projects_facts", "projects_note", "projects_subtasks", "projects_templates"))
        self.title_label.setText(TITLE)
        self.note_label.setText(CACHED)
        self.subtasks_label.setText(SUBTASKS)
        for label in (self.title_label, self.facts_label, self.note_label, self.subtasks_label):
            words.addWidget(label)
        self.refresh_button = RefreshButton(tokens, "Refresh projects")
        self.refresh_button.clicked.connect(self._refresh_clicked)
        self.icon = IconTile("project", "emerald", tokens, 44, 24)
        head.addWidget(self.icon, 0, Qt.AlignVCenter)
        head.addLayout(words, 1)
        head.addWidget(self.refresh_button, 0, Qt.AlignVCenter)
        self.col.addLayout(head)
        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.company = Dropdown(tokens, "Company", ((ANY, "Company: all"),))
        self.company.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.company.setMinimumContentsLength(20)
        self.company.view().setMinimumWidth(300)
        self.which = Dropdown(tokens, "Projects to show", ((ANY, "All projects"), ("pending", "With pending tasks"), ("warning", "With a warning")))
        self.search = SearchField(tokens, "Search project")
        self.search.setMinimumWidth(180)
        self.search.setMaximumWidth(380)
        self.search.searched.connect(lambda _text: self._fill())
        for box in (self.company, self.which):
            box.currentIndexChanged.connect(lambda _i: self._fill())
        bar.addWidget(self.company, 0)
        bar.addWidget(self.which, 0)
        bar.addWidget(self.search, 2)
        bar.addStretch(1)
        self.col.addLayout(bar)
        self.message = MessagePanel(tokens, "projects_message")
        self.col.addWidget(self.message)
        self.groups = QVBoxLayout()
        self.groups.setSpacing(24)
        self.col.addLayout(self.groups)
        self.col.addWidget(self.templates_label)
        self.col.addStretch(1)
        self.scroll.setWidget(canvas)
        self.stack.addWidget(self.scroll)

    @staticmethod
    def _label(name: str) -> QLabel:
        label = QLabel("")
        label.setObjectName(name)
        label.setTextFormat(Qt.PlainText)
        label.setWordWrap(True)
        return label

    # navigation
    @property
    def showing_project(self) -> bool:
        return self.stack.currentIndex() == 1

    def open_project(self, card: ProjectCard) -> None:
        fade = CrossFade.over(self.stack) if not self.showing_project else None
        self.stack.setCurrentIndex(1)
        if fade is not None:
            fade.begin()
        self.detail.show_project(card)

    def show_list(self) -> None:
        if self.showing_project:
            fade = CrossFade.over(self.stack)
            self.stack.setCurrentIndex(0)
            if fade is not None:
                fade.begin()

    # data
    def ensure_loaded(self) -> None:
        if self._feed.overview is None:
            self.refresh_button.begin()
            self._feed.reload()

    def invalidate(self) -> None:
        self.refresh_button.finish(ok=False)
        self.detail.invalidate()

    def _refresh_clicked(self) -> None:
        if not self.refresh_button.busy:
            self.refresh_button.begin()
            self._ask()

    def _ask(self) -> None:
        self._feed.reload()
        self.sync_requested.emit()

    def _failed(self, why: str) -> None:
        self.refresh_button.finish(ok=False)
        if self._feed.overview is None:
            self._clear()
            self.message.show_message("error", f"Error: {why} Use Refresh to try again.")
        else:
            self.message.show_message("notice", f"The latest figures could not be read: {why} The ones below are from the reading before.")

    def _arrived(self, data: ProjectOverview) -> None:
        self.refresh_button.finish()
        chosen = self.company.key
        self.company.blockSignals(True)
        self.company.clear()
        self.company.addItem("Company: all", ANY)
        for g in data.companies:
            self.company.addItem(g.name, g.key)
        self.company.setCurrentIndex(max(0, self.company.findData(chosen)))
        self.company.blockSignals(False)
        self._fill()
        if self.showing_project and self.detail.project_id is not None:
            self.detail.reload(quiet=True)

    def _fits(self, c: ProjectCard) -> bool:
        text, only = self.search.text().strip().casefold(), self.which.key
        return (not text or text in c.name.casefold()) and (only == ANY or (c.pending > 0 if only == "pending" else warning_word(c) is not None))

    def _clear(self) -> None:
        for block in self.blocks:
            self.groups.removeWidget(block)
            block.hide()
            block.deleteLater()
        self.blocks = []

    def _fill(self) -> None:
        data = self._feed.overview
        if data is None:
            return
        place = self.scroll.verticalScrollBar().value()
        self._clear()
        for g in data.companies:
            cards = [c for c in g.cards if self._fits(c)] if self.company.key in (ANY, g.key) else []
            if cards:
                block = CompanyBlock(g, cards, self.tokens)
                block.chosen.connect(self.open_project)
                block.lay_out(self._columns)
                self.groups.addWidget(block)
                self.blocks.append(block)
        oldest = f"  ·  longest {data.oldest_seconds // 86_400:,} days in one stage" if data.oldest_seconds is not None else ""
        undated = f"  ·  {data.undated:,} without a date" if data.undated else ""
        known = bool(data.projects)
        self.facts_label.setText(f"{plural(data.projects, 'project', 'projects')}  ·  {plural(data.pending, 'pending task', 'pending tasks')}{oldest}{undated}  ·  {as_of_text(data.status.as_of)}" if known else "")
        self.facts_label.setVisible(known)
        self.templates_label.setVisible(bool(data.templates))
        names = ", ".join(f"{name} ({plural(pending, 'pending task', 'pending tasks')})" for name, pending in data.templates)
        self.templates_label.setText(f"Not shown and not counted: {plural(len(data.templates), 'template project', 'template projects')}: {names}.")
        state, note = data.status.state, data.status.note or ""
        if state in (NOT_SET_UP, NOT_SYNCED) and not known:
            self.message.show_message("unsynced", note)
        elif state == FAILED:
            self.message.show_message("notice" if known else "unsynced", f"The last sync of the projects did not succeed. {note}")
        elif state == NOT_SYNCED:
            self.message.show_message("notice", f"Not complete yet. {note}")
        elif not self.blocks:
            self.message.show_message("nothing", NOTHING_FOUND if known else NOTHING_THERE)
        else:
            self.message.clear()
        QTimer.singleShot(0, self.scroll, lambda: self.scroll.verticalScrollBar().setValue(place))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._columns = next(n for start, n in COLUMNS_FROM if self.width() >= start)
        for block in self.blocks:
            block.lay_out(self._columns)

    def _restyle(self) -> None:
        t = self.tokens
        self.icon.set_tokens(t)
        self.setStyleSheet(f"QWidget#projects_page, QWidget#projects_canvas, QWidget#projects_content, QScrollArea#projects_scroll {{ background: {t['bg']}; border: none; }} "
                           f"QLineEdit, QComboBox {{ border-color: {t['border_control']}; }} QLineEdit:hover, QComboBox:hover {{ border-color: {t['border_strong']}; }} "
                           f"QLineEdit:focus, QComboBox:focus {{ border-color: {t['focus']}; }}")
        self.facts_label.setStyleSheet(f"color: {t['text_secondary']}; font-size: {t['font_body']}pt; font-weight: {t['weight_semibold']}; background: transparent;")
        for label in (self.note_label, self.subtasks_label, self.templates_label):
            label.setStyleSheet(f"color: {t['text_muted']}; font-size: {t['font_caption']}pt; background: transparent;")
