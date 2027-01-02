# Project Stage Aging: read-only, from the synchronised data only. Nothing here talks to Odoo or can start a sync.
from __future__ import annotations
from datetime import datetime
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session
from app.api.common import NO_STORE, LinkInfo, Ref, link_base, link_info, to_ref
from app.api.deps import get_now, get_session
from app.api.project_access import require_project_access
from app.auth.service import Principal
from app.projects import stage_aging as aging
from app.purchases.links import build_task_url
from app.purchases.receipts import _iso
from app.sync import project_status

router = APIRouter(prefix="/projects", tags=["projects"])
MAX_ID = 2_147_483_647

class ProjectStatusOut(BaseModel):
    state: Literal["not_set_up", "not_synced", "ok", "failed"]
    note: str | None
    as_of: str | None
    version: str                                   # another text whenever the pages may have changed

class ProjectCardOut(BaseModel):
    id: int
    name: str
    company: Ref | None
    stage: str | None                              # the stage of the project itself in Odoo
    state: Literal["active", "archived", "unconfirmed"]
    internal: bool                                 # made by Odoo for internal time sheets; Odoo's own project list leaves it out
    pending: int                                   # every pending task once, subtasks included
    subtasks: int
    undated: int                                   # pending tasks without a verified date
    oldest_seconds: int | None
    finished_with_pending: bool                    # the project is marked Done in Odoo, but tasks are still pending

class CompanyOut(BaseModel):
    company: Ref | None                            # null: Odoo has no company for these projects
    projects: int
    pending: int
    cards: list[ProjectCardOut]

class ExcludedOut(BaseModel):
    name: str
    pending: int

class OverviewOut(BaseModel):
    title: str
    status: ProjectStatusOut
    projects: int
    pending: int
    companies: list[CompanyOut]
    excluded_templates: list[ExcludedOut]

class TaskOut(BaseModel):
    id: int
    name: str
    subtask: bool
    parent: Ref | None
    assigned: str | None                           # null: nobody
    state: str
    state_label: str
    entered: str | None                            # null: the date could not be established
    basis: Literal["created", "stage_change", "source_history", "unavailable"]
    reason: Literal["not_checked", "not_readable", "inconsistent", "missing_data"] | None
    seconds_in_stage: int | None
    confirmed: bool                                # false: Odoo did not return the task at the last check
    record_url: str | None

class StageOut(BaseModel):
    id: int | None
    name: str
    total: int
    tasks: list[TaskOut]

class DetailOut(BaseModel):
    status: ProjectStatusOut
    project: ProjectCardOut
    stages: list[StageOut]
    link: LinkInfo

def _status(session: Session) -> ProjectStatusOut:
    s = project_status.summary(session)
    return ProjectStatusOut(state=s.state, note=s.note, as_of=_iso(s.as_of), version=s.version)

def _card(c: aging.ProjectCard) -> ProjectCardOut:
    p = c.project
    return ProjectCardOut(id=p.id, name=p.name, company=to_ref(p.company), stage=p.stage, state=p.state, internal=p.internal, pending=c.pending, subtasks=c.subtasks, undated=c.undated,
                          oldest_seconds=c.oldest_seconds, finished_with_pending=p.finished and c.pending > 0)

@router.get("/status", response_model=ProjectStatusOut)
def status(response: Response, _: Principal = Depends(require_project_access), session: Session = Depends(get_session)) -> ProjectStatusOut:
    response.headers.update(NO_STORE)
    return _status(session)

@router.get("/overview", response_model=OverviewOut)
def overview(response: Response, principal: Principal = Depends(require_project_access), session: Session = Depends(get_session),
             now: datetime = Depends(get_now)) -> OverviewOut:
    response.headers.update(NO_STORE)
    found = _status(session)
    o = aging.Overview((), ()) if found.state == project_status.NOT_SET_UP else aging.overview(aging.load(session, principal.scope), now)
    return OverviewOut(title="Project Stage Aging", status=found, projects=sum(len(g.cards) for g in o.groups), pending=sum(g.pending for g in o.groups),
                       companies=[CompanyOut(company=to_ref(g.company), projects=len(g.cards), pending=g.pending, cards=[_card(c) for c in g.cards]) for g in o.groups],
                       excluded_templates=[ExcludedOut(name=c.project.name, pending=c.pending) for c in o.templates])

@router.get("/{project_id}/tasks", response_model=DetailOut)
def tasks(request: Request, response: Response, project_id: int = Path(ge=1, le=MAX_ID), principal: Principal = Depends(require_project_access),
          session: Session = Depends(get_session), now: datetime = Depends(get_now)) -> DetailOut:
    response.headers.update(NO_STORE)
    found, base = _status(session), link_base(request)
    d = None if found.state == project_status.NOT_SET_UP else aging.detail(aging.load(session, principal.scope), project_id, now)
    if d is None:
        raise HTTPException(status_code=404, detail="Not found")
    one = lambda t: TaskOut(id=t.id, name=t.name, subtask=t.parent is not None, parent=to_ref(t.parent), assigned=t.assigned, state=t.state, state_label=aging.STATE_LABELS[t.state],
                            entered=_iso(t.entered), basis=t.basis, reason=t.reason, seconds_in_stage=aging.seconds_of(t, now), confirmed=t.confirmed, record_url=build_task_url(base, t.id))
    return DetailOut(status=found, project=_card(d.card), stages=[StageOut(id=s.id, name=s.name, total=len(s.tasks), tasks=[one(t) for t in s.tasks]) for s in d.stages],
                     link=link_info(base))
