# How far the syncs for Project Stage Aging are. They are looked at on their own: a problem here never delays, blocks or colours the other syncs.
from __future__ import annotations
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from sqlalchemy import func, inspect, or_, select
from sqlalchemy.orm import Session
from app.models.sync import SOURCE_TEST, STATUS_RUNNING, STATUS_SUCCESS, SyncRun, SyncState
from app.models.tracking import TaskStageTracking
from app.sync import status
from app.sync.approved_fields import PENDING_TASKS, PROJECT, PROJECT_MODELS, SYNC_APPROVED_FIELDS, TASK, TASK_STAGE
from app.sync.odoo_provider import valid_odoo_datetime

LIST, TASK_START, TASK_CHANGES, TASK_CHECK = "project_list", "task_start", "task_changes", "open_tasks"      # the kind of a run, kept in its report
STARTED, MISSING, MOVED, COMPARED = "tasks_started", "missing", "moved", "updates_compared"
NOT_SET_UP, NOT_SYNCED, OK, FAILED = "not_set_up", "not_synced", "ok", "failed"
NOT_SET_UP_TEXT = "Project Stage Aging is not set up yet: database migration 0009 has not been run."
NOT_SYNCED_TEXT = "The projects have not been read from Odoo yet. This happens by itself while an administrator or a management user is signed in."

def table_ready(session: Session) -> bool:
    return inspect(session.connection()).has_table(TaskStageTracking.__tablename__)

def start_of_tasks() -> str:
    return hashlib.sha256(json.dumps([PENDING_TASKS, list(SYNC_APPROVED_FIELDS[TASK])]).encode()).hexdigest()[:16]

def _runs(*models: str):
    return SyncRun.source_environment == SOURCE_TEST, SyncRun.model.in_(models)

def last_success(session: Session, model: str, *kinds: str) -> datetime | None:
    return session.scalar(select(func.max(SyncRun.started_at)).where(*_runs(model), SyncRun.status == STATUS_SUCCESS, status._kind().in_(kinds)))

def last_start(session: Session) -> datetime | None:
    return session.scalar(select(func.max(SyncRun.started_at)).where(*_runs(*PROJECT_MODELS)))

def started(session: Session) -> bool:               # the pending tasks were read once, with today's fields, and changes can be read from there
    state = session.get(SyncState, (SOURCE_TEST, TASK), populate_existing=True)
    return state is not None and valid_odoo_datetime(state.watermark_write_date) and session.scalar(select(SyncRun.id).where(
        *_runs(TASK), SyncRun.status == STATUS_SUCCESS, SyncRun.reconcile_report[STARTED].as_string() == start_of_tasks()).limit(1)) is not None

def compared(session: Session) -> bool:              # a sync has already compared the known dates with every later "Last Stage Update"
    return session.scalar(select(SyncRun.id).where(*_runs(TASK), SyncRun.status == STATUS_SUCCESS, SyncRun.reconcile_report[COMPARED].as_integer() == 1).limit(1)) is not None

def missing(session: Session, model: str) -> frozenset[int]:      # known records that Odoo did not return any more: deleted, or no longer visible to the account
    report = session.scalar(select(SyncRun.reconcile_report).where(*_runs(model), SyncRun.status == STATUS_SUCCESS, status._kind() == (TASK_CHECK if model == TASK else LIST))
                            .order_by(SyncRun.id.desc()).limit(1))
    return frozenset(i for i in (report or {}).get(MISSING, ()) if isinstance(i, int))

@dataclass(frozen=True)
class ProjectStatus:
    state: str
    note: str | None
    as_of: datetime | None
    version: str                                     # another text whenever what the pages show may have changed

def summary(session: Session) -> ProjectStatus:
    if not table_ready(session):
        return ProjectStatus(NOT_SET_UP, NOT_SET_UP_TEXT, None, NOT_SET_UP)
    newest = {m: session.scalar(select(SyncRun).where(*_runs(m), SyncRun.status != STATUS_RUNNING, or_(SyncRun.error_code.is_(None), SyncRun.error_code != status.STOPPED))
                                .order_by(SyncRun.id.desc()).limit(1)) for m in PROJECT_MODELS}
    bad = [r for r in newest.values() if r is not None and r.status != STATUS_SUCCESS]
    complete = started(session) and all(last_success(session, m, LIST) is not None for m in (PROJECT, TASK_STAGE))
    report = SyncRun.reconcile_report
    changed = session.scalar(select(func.max(SyncRun.id)).where(*_runs(*PROJECT_MODELS), SyncRun.status != STATUS_RUNNING, or_(
        SyncRun.records_inserted + SyncRun.records_updated > 0, report[MOVED].as_integer() > 0, report["missing_changed"].as_integer() > 0, status._kind() == TASK_START))) or 0
    state = FAILED if bad else OK if complete else NOT_SYNCED
    note = status.MESSAGES.get(max(bad, key=lambda r: r.id).error_code or "", status.OTHER_MESSAGE) if bad else None if complete else NOT_SYNCED_TEXT
    return ProjectStatus(state, note, last_success(session, TASK, TASK_START, TASK_CHANGES) if complete else None, f"{changed}.{state}.{int(complete)}")
