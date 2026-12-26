from __future__ import annotations
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Protocol
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from app.models.sync import SOURCE_TEST, OdooRecord
from app.models.tracking import (ORIGIN_BASELINE, ORIGIN_SOURCE_HISTORY, READY_STATE, WAITING_STATES,
                                 PickingReadyTracking)
from app.sync import ready_tracking
from app.sync.lease import LeaseLost
from app.sync.provider import ProviderError

BATCH = 100
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"                   # the source system sends UTC without a zone
CLOCK_SKEW = timedelta(minutes=5)
# The history stores the status LABEL, not the technical value. Any other label is treated as unreadable.
STATE_LABELS = {"Draft": "draft", "Waiting Another Operation": "waiting", "Waiting": "confirmed", "Ready": READY_STATE,
                "Done": "done", "Cancelled": "cancel"}
# Errors after which further requests are pointless or unwise. Others only cost the batch they happened in.
NOT_FATAL = frozenset({"api_error", "bad_response"})

VERIFIED, OTHER_PREVIOUS, NO_CHANGE = "verified", "ready_from_other", "no_change"

@dataclass(frozen=True)
class HistoryMessage:
    message_id: int
    date: str
    changes: tuple[tuple[int, str, str], ...] = ()      # (tracking id, old status label, new status label)
    readable: bool = True

class HistoryProvider(Protocol):
    def message_ids(self, picking_ids: list[int]) -> dict[int, int]: ...             # message id -> picking id
    def messages(self, message_ids: list[int]) -> list[HistoryMessage]: ...

@dataclass(frozen=True)
class Outcome:
    picking_id: int
    kind: str
    checked_message_id: int
    expected_checked: int | None                         # the row's marker when it was read, re-checked before writing
    ready_at: datetime | None = None
    from_state: str | None = None
    message_id: int | None = None

@dataclass
class HistoryReport:
    targets: int = 0
    outcomes: list[Outcome] = field(default_factory=list)
    unchanged: int = 0                                   # no new message since the last complete check
    problems: Counter = field(default_factory=Counter)   # reason -> receipts left as they were
    error_code: str | None = None                        # set when the step stopped early
    written: Counter = field(default_factory=Counter)    # filled by apply()

@dataclass(frozen=True)
class _Target:
    picking_id: int
    checked: int | None
    verified: bool

def _targets(session: Session, run_id: int | None) -> list[_Target]:
    stmt = (select(OdooRecord.odoo_id, OdooRecord.data).where(OdooRecord.source_environment == SOURCE_TEST,
            OdooRecord.model == ready_tracking.PICKING, OdooRecord.removed_at.is_(None),
            OdooRecord.data["state"].as_string() == READY_STATE).order_by(OdooRecord.odoo_id))
    if run_id is not None:
        stmt = stmt.where(OdooRecord.last_run_id == run_id)
    ready = [pid for pid, data in session.execute(stmt)
             if isinstance(data, dict) and data.get("state") == READY_STATE
             and ready_tracking.is_tracked_type(data.get("picking_type_id"))]
    T = PickingReadyTracking
    rows = {}
    for start in range(0, len(ready), ready_tracking.BATCH):
        rows.update({r.picking_id: r for r in session.scalars(select(T).where(
            T.source_environment == SOURCE_TEST, T.picking_id.in_(ready[start:start + ready_tracking.BATCH])))})
    out = []
    for pid in ready:
        row = rows.get(pid)
        held = row is not None and row.last_state == READY_STATE      # otherwise this is a new Ready period
        out.append(_Target(pid, row.history_checked_message_id if held else None,
                           held and row.ready_origin == ORIGIN_SOURCE_HISTORY))
    return out

def _evaluate(target: _Target, messages: list[HistoryMessage], now: datetime) -> tuple[Outcome | None, str | None]:
    newest = max(m.message_id for m in messages)
    changes = []
    for m in messages:
        if not m.readable:
            return None, "unreadable_entry"
        for tracking_id, old, new in m.changes:
            try:
                when = datetime.strptime(m.date, DATE_FORMAT).replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                return None, "unreadable_date"
            if when > now + CLOCK_SKEW:
                return None, "date_in_the_future"
            if old not in STATE_LABELS or new not in STATE_LABELS:
                return None, "unrecognised_status_label"
            changes.append((when, tracking_id, STATE_LABELS[old], STATE_LABELS[new], m.message_id))
    changes.sort()
    if not changes:
        return Outcome(target.picking_id, NO_CHANGE, newest, target.checked), None
    if any(a[3] != b[2] for a, b in zip(changes, changes[1:])) or (target.verified and changes[0][2] != READY_STATE):
        return None, "gap_between_status_changes"
    when, _, old, new, message_id = changes[-1]                    # the LATEST change is what made the current Ready period
    if new != READY_STATE:
        return None, "latest_change_is_not_to_ready"               # contradicts the receipt just read: try again later
    if old not in WAITING_STATES:
        return Outcome(target.picking_id, OTHER_PREVIOUS, newest, target.checked), None
    return Outcome(target.picking_id, VERIFIED, newest, target.checked, when, old, message_id), None

def _batches(pending: list[tuple[_Target, list[int]]]):
    group, size = [], 0
    for target, ids in pending:
        if group and size + len(ids) > BATCH:
            yield group
            group, size = [], 0
        group.append((target, ids))
        size += len(ids)
    if group:
        yield group

def collect(session_factory: sessionmaker[Session], provider: HistoryProvider, run_id: int | None,
            heartbeat: Callable[[], None], clock: Callable[[], datetime]) -> HistoryReport:
    report = HistoryReport()
    try:
        with session_factory() as s:
            targets = _targets(s, run_id)
        report.targets = len(targets)
        pending: list[tuple[_Target, list[int]]] = []
        for start in range(0, len(targets), BATCH):
            chunk = targets[start:start + BATCH]
            heartbeat()
            try:
                found = provider.message_ids([t.picking_id for t in chunk])
            except ProviderError as exc:
                if exc.code not in NOT_FATAL:
                    raise
                report.problems[exc.code] += len(chunk)
                continue
            by_picking: dict[int, list[int]] = {}
            for message_id, picking_id in found.items():
                by_picking.setdefault(picking_id, []).append(message_id)
            for t in chunk:
                new = sorted(i for i in by_picking.get(t.picking_id, ()) if i > (t.checked or 0))
                if new:
                    pending.append((t, new))
                else:
                    report.unchanged += 1
        for group in _batches(pending):
            got: dict[int, HistoryMessage] = {}
            wanted = [i for _, ids in group for i in ids]
            failed = None
            for start in range(0, len(wanted), BATCH):          # more than once only for one very long history
                heartbeat()
                try:
                    got.update({m.message_id: m for m in provider.messages(wanted[start:start + BATCH])})
                except ProviderError as exc:
                    if exc.code not in NOT_FATAL:
                        raise
                    failed = exc.code
                    break
            for t, ids in group:
                if failed or any(i not in got for i in ids):
                    report.problems[failed or "messages_missing"] += 1
                    continue
                outcome, why = _evaluate(t, [got[i] for i in ids], clock())
                if outcome is None:
                    report.problems[why] += 1
                else:
                    report.outcomes.append(outcome)
    except LeaseLost:
        raise
    except ProviderError as exc:
        report.error_code = exc.code
    except Exception as exc:                 # the text could hold source data: only the type name is kept
        report.error_code = f"internal_error:{type(exc).__name__}"
    return report

def apply(session: Session, report: HistoryReport, observed_at: datetime) -> None:
    for o in report.outcomes:
        row = session.get(PickingReadyTracking, (SOURCE_TEST, o.picking_id), with_for_update=True, populate_existing=True)
        if row is None or row.last_state != READY_STATE or row.history_checked_message_id != o.expected_checked:
            report.written["skipped"] += 1
            continue
        if o.kind == VERIFIED:
            row.ready_since, row.ready_origin, row.ready_from_state = o.ready_at, ORIGIN_SOURCE_HISTORY, o.from_state
            row.history_message_id = o.message_id
            if row.waiting_since is not None and row.waiting_since > o.ready_at:
                row.waiting_since = None                     # observed after the real change: it belongs to nothing
        elif o.kind == OTHER_PREVIOUS and row.ready_origin == ORIGIN_SOURCE_HISTORY:
            # a COMPLETE newer history shows the current Ready period did not start from Waiting: the stored time is over
            row.ready_since, row.ready_origin, row.ready_from_state = observed_at, ORIGIN_BASELINE, None
            row.history_message_id = row.waiting_since = None
        row.history_checked_message_id = o.checked_message_id
        report.written[o.kind] += 1
    session.flush()
