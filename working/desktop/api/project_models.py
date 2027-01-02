# Response models and checks for Project Stage Aging
from __future__ import annotations
from dataclasses import dataclass
from typing import Any
from desktop.api.errors import UnexpectedResponse
from desktop.api.models import _mapping, _need
from desktop.api.purchase_models import TASK_MODEL, _count, _is_id, _name, parse_link_info, validate_record_link

NOT_SET_UP, NOT_SYNCED, OK, FAILED = "not_set_up", "not_synced", "ok", "failed"
STATES = (NOT_SET_UP, NOT_SYNCED, OK, FAILED)
ACTIVE, ARCHIVED, UNCONFIRMED = "active", "archived", "unconfirmed"
UNAVAILABLE = "unavailable"
BASES = ("created", "stage_change", "source_history", UNAVAILABLE)
REASONS = ("not_checked", "not_readable", "inconsistent", "missing_data")
NO_COMPANY, NO_COMPANY_KEY = "No Company", "none"
MAX_ROWS = 5_000

@dataclass(frozen=True)
class ProjectStatus:
    state: str
    note: str | None
    as_of: str | None
    version: str

@dataclass(frozen=True)
class ProjectCard:
    id: int
    name: str
    company: str | None
    stage: str | None
    state: str
    internal: bool
    pending: int
    subtasks: int
    undated: int
    oldest_seconds: int | None
    finished_with_pending: bool

@dataclass(frozen=True)
class CompanyGroup:
    key: str                                             # the number of the company, or "none"
    name: str
    projects: int
    pending: int
    cards: tuple[ProjectCard, ...]

@dataclass(frozen=True)
class ProjectOverview:
    status: ProjectStatus
    projects: int
    pending: int
    companies: tuple[CompanyGroup, ...]
    templates: tuple[tuple[str, int], ...]               # left out: (name, pending tasks)

    @property
    def undated(self) -> int:
        return sum(c.undated for g in self.companies for c in g.cards)

    @property
    def oldest_seconds(self) -> int | None:
        return max((c.oldest_seconds for g in self.companies for c in g.cards if c.oldest_seconds is not None), default=None)

@dataclass(frozen=True)
class TaskRow:
    id: int
    name: str
    subtask: bool
    parent: str | None
    assigned: str | None
    state_label: str
    entered: str | None
    basis: str
    reason: str | None
    seconds: int | None
    confirmed: bool
    link: str | None

@dataclass(frozen=True)
class StageGroup:
    key: str
    name: str
    total: int
    tasks: tuple[TaskRow, ...]

@dataclass(frozen=True)
class ProjectDetail:
    status: ProjectStatus
    project: ProjectCard
    stages: tuple[StageGroup, ...]

def _one_of(value: str | None, allowed: tuple) -> str | None:
    if value not in allowed:
        raise UnexpectedResponse()
    return value

def _items(d: Any, key: str) -> list:
    value = _mapping(d).get(key)
    if not isinstance(value, list) or len(value) > MAX_ROWS:
        raise UnexpectedResponse()
    return value

def _optional_count(d: Any, key: str) -> int | None:
    return None if d.get(key) is None else _count(d, key)

def parse_project_status(data: Any) -> ProjectStatus:
    d = _mapping(data)
    return ProjectStatus(_one_of(_need(d, "state", str), STATES), _need(d, "note", str, optional=True), _need(d, "as_of", str, optional=True), _need(d, "version", str))

def _card(data: Any) -> ProjectCard:
    d = _mapping(data)
    out = ProjectCard(_need(d, "id", int), _need(d, "name", str), _name(d, "company"), _need(d, "stage", str, optional=True), _one_of(_need(d, "state", str), (ACTIVE, ARCHIVED, UNCONFIRMED)),
                      _need(d, "internal", bool), _count(d, "pending"), _count(d, "subtasks"), _count(d, "undated"), _optional_count(d, "oldest_seconds"), _need(d, "finished_with_pending", bool))
    if not _is_id(out.id) or max(out.subtasks, out.undated) > out.pending or (out.oldest_seconds is None) != (out.pending == out.undated) or (out.finished_with_pending and not out.pending):
        raise UnexpectedResponse()
    return out

def _company(data: Any) -> CompanyGroup:
    d = _mapping(data)
    name, cards = _name(d, "company"), tuple(_card(c) for c in _items(d, "cards"))
    out = CompanyGroup(NO_COMPANY_KEY if name is None else str(_mapping(d["company"])["id"]), NO_COMPANY if name is None else name, _count(d, "projects"), _count(d, "pending"), cards)
    if out.projects != len(cards) or out.pending != sum(c.pending for c in cards) or any(c.company != name for c in cards):
        raise UnexpectedResponse()                       # totals that do not add up are never shown
    return out

def parse_project_overview(data: Any) -> ProjectOverview:
    d = _mapping(data)
    groups = tuple(_company(g) for g in _items(d, "companies"))
    out = ProjectOverview(parse_project_status(d.get("status")), _count(d, "projects"), _count(d, "pending"), groups,
                          tuple((_need(_mapping(t), "name", str), _count(t, "pending")) for t in _items(d, "excluded_templates")))
    ids = [c.id for g in groups for c in g.cards]
    if out.projects != len(ids) or len(set(ids)) != len(ids) or out.pending != sum(g.pending for g in groups):
        raise UnexpectedResponse()
    return out

def _task(data: Any, base: str | None) -> TaskRow:
    d = _mapping(data)
    number, basis, reason = _need(d, "id", int), _one_of(_need(d, "basis", str), BASES), _need(d, "reason", str, optional=True)
    out = TaskRow(number, _need(d, "name", str), _need(d, "subtask", bool), _name(d, "parent"), _need(d, "assigned", str, optional=True), _need(d, "state_label", str),
                  _need(d, "entered", str, optional=True), basis, reason, _optional_count(d, "seconds_in_stage"), _need(d, "confirmed", bool),
                  validate_record_link(d.get("record_url"), number, base, TASK_MODEL))
    dated = basis != UNAVAILABLE
    if not _is_id(number) or (out.entered is not None) != dated or (out.seconds is not None) != dated or (reason is None) != dated or out.subtask != (out.parent is not None):
        raise UnexpectedResponse()                       # no age without a date, and no date without its source
    if reason is not None:
        _one_of(reason, REASONS)
    return out

def parse_project_detail(data: Any) -> ProjectDetail:
    d = _mapping(data)
    base, project, stages = parse_link_info(d.get("link")).base, _card(d.get("project")), []
    for s in _items(d, "stages"):
        number = _need(_mapping(s), "id", int, optional=True)
        stages.append(StageGroup("none" if number is None else str(number), _need(s, "name", str), _count(s, "total"), tuple(_task(t, base) for t in _items(s, "tasks"))))
    ids = [t.id for s in stages for t in s.tasks]
    if any(s.total != len(s.tasks) for s in stages) or len(ids) != project.pending or len(set(ids)) != len(ids):
        raise UnexpectedResponse()
    return ProjectDetail(parse_project_status(d.get("status")), project, tuple(stages))
