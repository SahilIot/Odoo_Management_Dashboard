# Project Stage Aging - the pending tasks of every project, by their current stage, and how long each one has been there. From the synchronised data only.
from __future__ import annotations
from dataclasses import dataclass, replace
from datetime import datetime
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.auth.scope import DepartmentScope, scoped_project_records
from app.models.sync import SOURCE_TEST, OdooRecord
from app.models.tracking import ENTRY_UNAVAILABLE, TaskStageTracking
from app.purchases.rules import as_utc, parse_odoo_datetime, relation_pair, valid_record_id
from app.sync import project_status
from app.sync.approved_fields import PROJECT, TASK, TASK_STAGE
from app.sync.task_tracking import NOT_CHECKED, is_pending, waiting

# A template is left out only when both its exact name and its exact stage in Odoo say so. The stage alone is not enough: it also holds real projects.
TEMPLATE_PROJECTS, TEMPLATE_STAGE, FINISHED_STAGE = frozenset({"project templete", "[Template] PR & ECR"}), "Templetes", "Done"
STATE_LABELS = {"01_in_progress": "In Progress", "02_changes_requested": "Changes Requested", "03_approved": "Approved", "04_waiting_normal": "Waiting"}
NO_STAGE = "No stage"
ACTIVE, ARCHIVED, UNCONFIRMED = "active", "archived", "unconfirmed"      # unconfirmed: Odoo did not return the record at the last check
MAX_NAME = 256

@dataclass(frozen=True)
class Project:
    id: int
    name: str
    company: tuple[int, str] | None                        # exactly what Odoo says; never guessed from the name of the project
    stage: str | None
    state: str
    internal: bool

    @property
    def template(self) -> bool:
        return self.name in TEMPLATE_PROJECTS and self.stage == TEMPLATE_STAGE

    @property
    def finished(self) -> bool:
        return self.stage == FINISHED_STAGE

@dataclass(frozen=True)
class Task:
    id: int
    name: str
    project_id: int
    stage: tuple[int, str] | None
    state: str
    parent: tuple[int, str] | None                         # filled: it is a subtask
    assigned: str | None                                   # the names in "Assigned To"
    entered: datetime | None
    basis: str
    reason: str | None
    confirmed: bool

@dataclass(frozen=True)
class Board:
    projects: dict[int, Project]
    tasks: tuple[Task, ...]                                # every pending task once
    stages: dict[int, tuple[int, str]]                     # number -> (order, name)

@dataclass(frozen=True)
class ProjectCard:
    project: Project
    pending: int
    subtasks: int
    undated: int
    oldest_seconds: int | None

@dataclass(frozen=True)
class CompanyGroup:
    company: tuple[int, str] | None
    cards: tuple[ProjectCard, ...]

    @property
    def pending(self) -> int:
        return sum(c.pending for c in self.cards)

@dataclass(frozen=True)
class Overview:
    groups: tuple[CompanyGroup, ...]
    templates: tuple[ProjectCard, ...]                     # left out of the groups and of every total

@dataclass(frozen=True)
class StageGroup:
    id: int | None
    name: str
    tasks: tuple[Task, ...]

@dataclass(frozen=True)
class Detail:
    card: ProjectCard
    stages: tuple[StageGroup, ...]

def _name(value: object, other: str) -> str:
    return value[:MAX_NAME] if isinstance(value, str) and value.strip() else other

def load(session: Session, scope: DepartmentScope) -> Board:
    gone = {m: project_status.missing(session, m) for m in (PROJECT, TASK)}
    tracked = {r.task_id: r for r in session.scalars(select(TaskStageTracking).where(TaskStageTracking.source_environment == SOURCE_TEST))}
    compared = project_status.compared(session)
    projects, stages, tasks, seen = {}, {}, [], {}
    for row in session.scalars(scoped_project_records(scope).order_by(OdooRecord.odoo_id)):
        d = row.data if isinstance(row.data, dict) else {}
        if not valid_record_id(row.odoo_id):
            continue
        if row.model == PROJECT:
            stage = relation_pair(d.get("stage_id"))
            projects[row.odoo_id] = Project(row.odoo_id, _name(d.get("name"), f"Project {row.odoo_id}"), relation_pair(d.get("company_id")), stage[1] if stage else None,
                                            UNCONFIRMED if row.odoo_id in gone[PROJECT] else ARCHIVED if d.get("active") is False else ACTIVE, d.get("is_internal_project") is True)
        elif row.model == TASK_STAGE:
            order = d.get("sequence")
            stages[row.odoo_id] = (order if isinstance(order, int) else 0, _name(d.get("name"), f"Stage {row.odoo_id}"))
        elif is_pending(d):
            project, stage = relation_pair(d.get("project_id")), relation_pair(d.get("stage_id"))
            if project is None:
                continue
            seen[project[0]] = project[1]
            track = tracked.get(row.odoo_id)
            held = track if track is not None and stage is not None and track.stage_id == stage[0] else None
            if held is not None and waiting(held, parse_odoo_datetime(d.get("date_last_stage_update")), compared):
                held = None
            tasks.append(Task(row.odoo_id, _name(d.get("name"), f"Task {row.odoo_id}"), project[0], stage, d["state"],
                              relation_pair(d.get("parent_id")), _name(d.get("portal_user_names"), "") or None, held.stage_entry_at if held else None,
                              held.entry_origin if held else ENTRY_UNAVAILABLE, held.unavailable_reason if held else NOT_CHECKED, row.odoo_id not in gone[TASK]))
    for number, name in seen.items():                      # a pending task is never hidden because its project could not be read
        projects.setdefault(number, Project(number, name, None, None, UNCONFIRMED, False))
    tasks = [t if t.stage is None else _renamed(t, stages) for t in tasks]
    return Board(projects, tuple(tasks), stages)

def _renamed(task: Task, stages: dict[int, tuple[int, str]]) -> Task:      # the name of today, also when the task itself has not changed since the stage was renamed
    return replace(task, stage=(task.stage[0], stages[task.stage[0]][1])) if task.stage[0] in stages else task

def seconds_of(task: Task, now: datetime) -> int | None:
    return None if task.entered is None else max(0, int((as_utc(now) - task.entered).total_seconds()))

def _card(project: Project, tasks: list[Task], now: datetime) -> ProjectCard:
    ages = [a for a in (seconds_of(t, now) for t in tasks) if a is not None]
    return ProjectCard(project, len(tasks), sum(t.parent is not None for t in tasks), sum(t.entered is None for t in tasks), max(ages, default=None))

def _by_project(board: Board) -> dict[int, list[Task]]:
    out: dict[int, list[Task]] = {}
    for t in board.tasks:
        out.setdefault(t.project_id, []).append(t)
    return out

def overview(board: Board, now: datetime) -> Overview:
    tasks, groups, templates = _by_project(board), {}, []
    for p in board.projects.values():
        card = _card(p, tasks.get(p.id, []), now)
        if p.template:
            templates.append(card)
        elif card.pending or p.state == ACTIVE:            # archived and no longer returned projects are only shown while tasks are pending
            groups.setdefault(p.company[0] if p.company else None, []).append(card)
    order = lambda c: (c.project.internal, -c.pending, c.project.name.casefold(), c.project.id)      # Odoo's own internal projects stand at the end of their company
    found = [CompanyGroup(cards[0].project.company, tuple(sorted(cards, key=order))) for cards in groups.values()]
    found.sort(key=lambda g: (g.company is None, g.company[1].casefold() if g.company else "", g.company[0] if g.company else 0))      # "No company" comes last
    return Overview(tuple(found), tuple(sorted(templates, key=order)))

def detail(board: Board, project_id: int, now: datetime) -> Detail | None:
    project = board.projects.get(project_id)
    if project is None or project.template:
        return None
    tasks, groups = _by_project(board).get(project_id, []), {}
    for t in tasks:
        groups.setdefault(t.stage, []).append(t)
    place = lambda stage: (stage is None, board.stages.get(stage[0], (1_000_000, ""))[0] if stage else 0, stage[0] if stage else 0)
    longest = lambda t: (t.entered is None, t.entered.timestamp() if t.entered else 0, t.id)      # the longest time in the stage first, no date last
    return Detail(_card(project, tasks, now), tuple(StageGroup(s[0] if s else None, s[1] if s else NO_STAGE, tuple(sorted(groups[s], key=longest))) for s in sorted(groups, key=place)))
