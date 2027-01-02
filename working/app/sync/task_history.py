# When project tasks changed their stage, from Odoo's own history. Only record numbers and times are stored, never a text and never the name of a stage.
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import zip_longest
from typing import Callable, Protocol
from app.sync.lease import LeaseLost
from app.sync.provider import ProviderError
from app.sync.ready_history import DATE_FORMAT, NOT_FATAL

BATCH = 100
MAX_TASKS = 300                                      # of one sync; the others follow with the next ones

@dataclass(frozen=True)
class StageMessage:
    message_id: int
    date: str
    tracking_ids: tuple[int, ...] = ()               # one for every change of the stage noted in this entry
    readable: bool = True
    to: tuple[str | None, ...] = field(default=(), repr=False)      # the name of the new stage at that time; only compared, never stored
    other: bool = field(default=False, compare=False)                # a change of the status or the project is noted in it: these also set "Last Stage Update"

class TaskHistoryProvider(Protocol):
    def task_message_ids(self, task_ids: list[int]) -> dict[int, int]: ...            # message id -> task id
    def task_messages(self, message_ids: list[int]) -> list[StageMessage]: ...

@dataclass(frozen=True)
class TaskHistory:
    newest: int | None                               # the newest entry looked at; None: the task has none that can be seen
    readable: bool = True
    changes: int = 0
    last_change: datetime | None = None              # the latest change of the stage is the one into the current stage
    last_message: int | None = None
    last_to: str | None = field(default=None, repr=False)
    noted: tuple[datetime, ...] = ()                 # every moment at which a change of the stage, the status or the project was noted

@dataclass
class TaskHistories:
    found: dict[int, TaskHistory] = field(default_factory=dict)      # a task that could not be read completely is not here: it is asked for again
    unchanged: set[int] = field(default_factory=set)                 # no new entry since the last look
    error_code: str | None = None

def read_history(messages: list[StageMessage], newest: int) -> TaskHistory:
    changes, noted = [], []
    for m in messages:
        if not m.readable:
            return TaskHistory(newest, readable=False)
        if m.tracking_ids or m.other:
            try:
                when = datetime.strptime(m.date, DATE_FORMAT).replace(tzinfo=timezone.utc)
            except ValueError:
                return TaskHistory(newest, readable=False)
            noted.append(when)
            changes += [(when, tracking_id, m.message_id, to) for tracking_id, to in zip_longest(m.tracking_ids, m.to)]
    if not changes:
        return TaskHistory(newest, noted=tuple(noted))
    when, _, message_id, to = max(changes, key=lambda c: c[:2])
    return TaskHistory(newest, changes=len(changes), last_change=when, last_message=message_id, last_to=to, noted=tuple(noted))

def collect(targets: list[tuple[int, int | None]], provider: TaskHistoryProvider, heartbeat: Callable[[], None]) -> TaskHistories:
    # TARGETS: (task id, the newest entry already looked at). Network reads only.
    out = TaskHistories()
    try:
        for start in range(0, len(targets[:MAX_TASKS]), BATCH):
            chunk = targets[:MAX_TASKS][start:start + BATCH]
            heartbeat()
            try:
                of_task: dict[int, list[int]] = {}
                for message_id, task_id in provider.task_message_ids([t for t, _ in chunk]).items():
                    of_task.setdefault(task_id, []).append(message_id)
                todo = {}
                for task_id, checked in chunk:
                    ids = sorted(of_task.get(task_id, ()))
                    if not ids:
                        out.found[task_id] = TaskHistory(None)
                    elif checked == ids[-1]:
                        out.unchanged.add(task_id)
                    else:
                        todo[task_id] = ids
                wanted, got = [i for ids in todo.values() for i in ids], {}
                for first in range(0, len(wanted), BATCH):
                    heartbeat()
                    got.update({m.message_id: m for m in provider.task_messages(wanted[first:first + BATCH])})
            except ProviderError as exc:
                if exc.code not in NOT_FATAL:
                    raise
                continue
            for task_id, ids in todo.items():
                if all(i in got for i in ids):
                    out.found[task_id] = read_history([got[i] for i in ids], ids[-1])
    except LeaseLost:
        raise
    except ProviderError as exc:
        out.error_code = exc.code
    except Exception as exc:                         # the text could hold source data: only the type name is kept
        out.error_code = f"internal_error:{type(exc).__name__}"
    return out
