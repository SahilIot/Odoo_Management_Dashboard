
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.models.sync import SOURCE_TEST, OdooRecord
from app.models.tracking import ENTRY_CREATED, ENTRY_HISTORY, ENTRY_STAGE_CHANGE, ENTRY_UNAVAILABLE, TaskStageTracking
from app.purchases.rules import parse_odoo_datetime, relation_pair
from app.sync.approved_fields import PENDING_TASK_STATES, TASK, TASK_STAGE
from app.sync.task_history import TaskHistories, TaskHistory

TOLERANCE = timedelta(seconds=60)
GAP = timedelta(hours=1)                             # so far "Last Stage Update" may be from everything the history knows; otherwise something happened without a trace
NOT_CHECKED, NOT_READABLE, INCONSISTENT, MISSING_DATA = "not_checked", "not_readable", "inconsistent", "missing_data"

@dataclass(frozen=True)
class Facts:
    stage_id: int
    created: datetime | None
    earlier: int | None                              # seconds in all other stages; None: unknown
    moved: bool                                      # it has been in another stage
    updated: datetime | None                         # "Last Stage Update"

    @property
    def earliest(self) -> datetime | None:
        return None if self.created is None or self.earlier is None else self.created + timedelta(seconds=self.earlier)

@dataclass(frozen=True)
class Entry:
    origin: str
    at: datetime | None = None
    reason: str | None = None
    message_id: int | None = None

def is_pending(data: dict) -> bool:                  # its state decides, never the name of its stage
    return data.get("state") in PENDING_TASK_STATES and data.get("active") is not False

def facts_of(data: dict) -> Facts | None:
    stage, others = relation_pair(data.get("stage_id")), data.get("duration_tracking")
    if stage is None:
        return None
    known = isinstance(others, dict)
    return Facts(stage[0], parse_odoo_datetime(data.get("create_date")), int(sum(others.values())) if known else None, bool(others) if known else False,
                 parse_odoo_datetime(data.get("date_last_stage_update")))

def without_history(f: Facts) -> Entry | None:       # None: only the history can tell
    if f.earliest is None:
        return Entry(ENTRY_UNAVAILABLE, reason=MISSING_DATA)
    if f.updated is None or abs(f.updated - f.earliest) > TOLERANCE:
        return None
    return Entry(ENTRY_STAGE_CHANGE, f.updated) if f.moved else Entry(ENTRY_CREATED, f.created)

def with_history(f: Facts, h: TaskHistory, elsewhere: frozenset[str] = frozenset()) -> Entry:
    # ELSEWHERE: what the other stages are called today. A last noted change that led to one of them was not the one into the current stage. The names
    # prove nothing else: an unknown one may be the earlier name of the current stage.
    if not h.readable:
        return Entry(ENTRY_UNAVAILABLE, reason=NOT_READABLE)
    if h.last_change is None:                        # no change of the stage was ever noted
        return Entry(ENTRY_UNAVAILABLE, reason=NOT_READABLE if h.newest is None else INCONSISTENT) if f.moved else Entry(ENTRY_CREATED, f.created)
    latest = f.updated if f.updated is not None and f.updated >= f.earliest - TOLERANCE else None
    if not f.moved or h.last_to in elsewhere or h.last_change < f.earliest - TOLERANCE or (latest is not None and h.last_change > latest + TOLERANCE):
        return Entry(ENTRY_UNAVAILABLE, reason=INCONSISTENT)
    return Entry(ENTRY_HISTORY, h.last_change, message_id=h.last_message)

def _explained(f: Facts, h: TaskHistory) -> bool:
    return f.updated is None or any(abs(f.updated - when) <= GAP for when in (f.created, *h.noted) if when is not None)

def _elsewhere(session: Session) -> Callable[[int], frozenset[str]]:
    names = {i: d.get("name") for i, d in session.execute(select(OdooRecord.odoo_id, OdooRecord.data).where(
        OdooRecord.source_environment == SOURCE_TEST, OdooRecord.model == TASK_STAGE)) if isinstance(d, dict)}
    return lambda stage_id: frozenset(n for n in names.values() if isinstance(n, str) and n != names[stage_id]) if stage_id in names else frozenset()

def _pending(session: Session) -> dict[int, Facts]:
    stmt = select(OdooRecord.odoo_id, OdooRecord.data).where(OdooRecord.source_environment == SOURCE_TEST, OdooRecord.model == TASK, OdooRecord.removed_at.is_(None))
    found = {i: facts_of(d) for i, d in session.execute(stmt) if isinstance(d, dict) and is_pending(d)}
    return {i: f for i, f in found.items() if f is not None}

def _rows(session: Session) -> dict[int, TaskStageTracking]:
    return {r.task_id: r for r in session.scalars(select(TaskStageTracking).where(TaskStageTracking.source_environment == SOURCE_TEST))}

def _same_stay(row: TaskStageTracking | None, f: Facts) -> bool:      # the time in other stages grows as soon as the task leaves, also when it comes back
    return row is not None and row.stage_id == f.stage_id and f.earlier is not None and row.earlier_seconds == f.earlier

def _doubted(row: TaskStageTracking | None, f: Facts) -> bool:       # a doubt holds for the whole stay too: a stage that is renamed later proves nothing
    return row is not None and row.unavailable_reason == INCONSISTENT and row.stage_id == f.stage_id and f.earlier in (None, row.earlier_seconds)

def _unexplained_yet(row: TaskStageTracking, f: Facts, first: bool) -> bool:      # it has a date, but "Last Stage Update" is later and was not compared with the history so far
    return row.stage_entry_at is not None and f.updated is not None and f.updated - row.stage_entry_at > GAP and (first or row.last_stage_update_at != f.updated)

def waiting(row: TaskStageTracking, updated: datetime | None, compared: bool) -> bool:      # its date was never compared with this later update: it is not shown before that
    return row.stage_entry_at is not None and updated is not None and updated - row.stage_entry_at > GAP and (not compared or row.last_stage_update_at is None)

def targets(session: Session, *, again: bool, first: bool = False) -> list[tuple[int, int | None]]:
    # The tasks whose history has to be read; AGAIN: also those for which it gave no answer before, and dates to be compared once more. FIRST: no sync has compared any yet.
    rows, out, later = _rows(session), [], []
    for task_id, f in sorted(_pending(session).items()):
        if without_history(f) is not None:
            continue
        row = rows.get(task_id)
        if not _same_stay(row, f) or row.unavailable_reason == NOT_CHECKED:
            out.append((task_id, None))
        elif again and row.unavailable_reason == NOT_READABLE:      # with the hourly check, when there are new entries
            out.append((task_id, row.history_checked_message_id))
        elif (again or first) and _unexplained_yet(row, f, first):
            later.append((task_id, None))
    return out + later

def observe(session: Session, now: datetime, histories: TaskHistories, *, first: bool = False) -> int:
    # Writes what is known about every pending task; returns how many entry dates changed.
    rows, changed, elsewhere = _rows(session), 0, _elsewhere(session)
    for task_id, f in _pending(session).items():
        row, history = rows.get(task_id), histories.found.get(task_id)
        held, doubted = _same_stay(row, f), _doubted(row, f)
        open_ = held and _unexplained_yet(row, f, first)
        known = history is not None and history.readable and history.newest is not None      # an account that sees no entry at all has no answer, neither yes nor no
        shown_again = open_ and known and (first or row.last_stage_update_at is None)
        if held and row.stage_entry_at is not None:
            entry = Entry(row.entry_origin, row.stage_entry_at, message_id=row.history_message_id)                 # a date once proven holds for the whole stay,
            if open_ and known and not _explained(f, history):                                                     # unless something happened later that left no trace
                entry = Entry(ENTRY_UNAVAILABLE, reason=INCONSISTENT)
        elif doubted:
            entry = Entry(ENTRY_UNAVAILABLE, reason=INCONSISTENT)
        else:
            entry = without_history(f)
            if entry is None:
                entry = with_history(f, history, elsewhere(f.stage_id)) if history is not None else Entry(ENTRY_UNAVAILABLE, reason=row.unavailable_reason if held else NOT_CHECKED)
                if entry.at is not None and not _explained(f, history):
                    entry = Entry(ENTRY_UNAVAILABLE, reason=INCONSISTENT if known else NOT_READABLE)
        if row is None:
            row = TaskStageTracking(source_environment=SOURCE_TEST, task_id=task_id, first_observed_at=now)
            session.add(row)
        before = (row.stage_id, row.stage_entry_at, row.entry_origin, row.unavailable_reason)
        row.stage_id, row.stage_entry_at, row.entry_origin, row.unavailable_reason = f.stage_id, entry.at, entry.origin, entry.reason
        row.history_message_id, row.last_observed_at = entry.message_id, now
        if not open_ or known:
            row.last_stage_update_at = f.updated
        elif first:
            row.last_stage_update_at = None            # still to be compared, with one of the next syncs
        row.earlier_seconds = row.earlier_seconds if doubted else f.earlier
        if history is not None:
            row.history_checked_message_id = history.newest
        elif not held:
            row.history_checked_message_id = None
        changed += shown_again or before != (row.stage_id, row.stage_entry_at, row.entry_origin, row.unavailable_reason)
    session.flush()
    return changed
