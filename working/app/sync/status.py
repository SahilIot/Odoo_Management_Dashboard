# What the stored sync runs say: when each job last ran, what failed, and the summary the dashboard shows.
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session
from app.models.sync import (MODE_FULL, SOURCE_TEST, STATUS_FAILED, STATUS_PARTIAL, STATUS_RUNNING, STATUS_SUCCESS, SyncLease, SyncRun, SyncState)
from app.models.tracking import READY_STATE, PickingReadyTracking
from app.sync.approved_fields import START_FILTERS
from app.sync.autosync_settings import TEST_DATABASE, AutoSyncSettings
from app.sync.lease import db_now
from app.sync.odoo_provider import valid_odoo_datetime
from app.sync.service import ADDED_KINDS, AUTOMATIC, BACKFILL, FULL_READ_OFF, JOB_WORK, KIND, DATABASE, KIND_OPEN_RECEIPTS, NEI_JOB_WORK, ORIGIN, SCOPE, START, backfill_of, job_work_of, nei_job_work_of, start_of

RECEIPTS, QUALITY, ORDERS = "receipts", "quality", "orders"
AREAS: dict[str, tuple[str, ...]] = {RECEIPTS: ("stock.picking", "stock.move"), QUALITY: ("quality.alert.stage", "quality.alert"), ORDERS: tuple(START_FILTERS)}
MODELS = AREAS[RECEIPTS] + AREAS[QUALITY] + AREAS[ORDERS]
FULL_MODELS = tuple(m for m in MODELS if m not in START_FILTERS)      # read completely once, and again every day
STOPPED = "stopped"                                    # a run that ended because nobody needed it any more: not a failure
BLOCKING = frozenset({"auth_failed", "access_denied", "bad_configuration", "insecure_transport"})      # retrying cannot help
SLOW_RETRY = frozenset({"tls_failed", "host_unresolved"})
FIRST_RETRY, LAST_RETRY = timedelta(minutes=1), timedelta(minutes=30)

NOT_SYNCED, SYNCING, SYNCED, FAILED, PARTIAL, STALE = "not_synced", "syncing", "synced", "failed", "partial", "stale"
MESSAGES = {
    "auth_failed": "Odoo did not accept the API key.", "access_denied": "The Odoo account may not read this data.",
    "timeout": "Odoo did not answer in time.", "connection_failed": "The Odoo server could not be reached.",
    "tls_failed": "The certificate of the Odoo server could not be verified.", "host_unresolved": "The Odoo server name was not found.",
    "bad_response": "The answer from Odoo could not be read.", "http_status": "Odoo answered with an unexpected status.",
    "database_error": "The dashboard database reported an error.", "stale_run": "A sync was interrupted.",
    "lease_lost": "Another sync took over.", "limit": "A sync stopped at its record limit."}
OTHER_MESSAGE = "The last sync did not complete."
OTHER_DATABASE = "The stored data comes from another Odoo database, so automatic sync is paused. Stop the backend and run scripts/switch_odoo_database.py once."
SWITCHED_OFF = "Automatic sync is switched off in the settings of the backend (ODOO_AUTO_SYNC_ENABLED), so the data only changes after a manual sync."
FIRST_READ_GOES_ON = "The first synchronisation is under way: {done} of {all} parts are complete."
FIRST_READ_OFF = "The first complete read is switched off for this start of the backend (--no-daily-check)."


def _kind():
    return SyncRun.reconcile_report[KIND].as_string()

def _covers_model():                                   # every run except the hourly recheck of known receipts
    return or_(_kind().is_(None), _kind() != KIND_OPEN_RECEIPTS)

def _regular():                                        # the one-time read of an added type never delays, blocks or colours the other syncs
    return or_(_kind().is_(None), _kind().not_in(ADDED_KINDS))

def _all_of(model: str):
    return SyncRun.source_environment == SOURCE_TEST, SyncRun.model == model

def _of(model: str):
    return *_all_of(model), _regular()

def last_covered(session: Session, model: str) -> datetime | None:
    return session.scalar(select(SyncRun.started_at).where(*_of(model), SyncRun.status == STATUS_SUCCESS, _covers_model())
                          .order_by(SyncRun.id.desc()).limit(1))

def last_full(session: Session, model: str) -> tuple[datetime | None, str | None]:
    row = session.execute(select(SyncRun.started_at, SyncRun.reconcile_report[SCOPE].as_string()).where(
        *_of(model), SyncRun.status == STATUS_SUCCESS, SyncRun.mode == MODE_FULL).order_by(SyncRun.id.desc()).limit(1)).first()
    return (row[0], row[1]) if row else (None, None)

def last_recheck(session: Session, model: str) -> datetime | None:
    return session.scalar(select(SyncRun.started_at).where(*_of(model), SyncRun.status == STATUS_SUCCESS, _kind() == KIND_OPEN_RECEIPTS)
                          .order_by(SyncRun.id.desc()).limit(1))

def _read_once(session: Session, model: str, marker: str, part: str) -> bool:
    return session.scalar(select(SyncRun.id).where(*_all_of(model), SyncRun.status == STATUS_SUCCESS, SyncRun.reconcile_report[marker].as_string() == part)
                          .order_by(SyncRun.id.desc()).limit(1)) is not None

def backfilled(session: Session, model: str) -> bool:
    return _read_once(session, model, BACKFILL, backfill_of(model))

def job_work_read(session: Session, model: str) -> bool:
    return _read_once(session, model, JOB_WORK, job_work_of(model))

def nei_job_work_read(session: Session, model: str) -> bool:
    return _read_once(session, model, NEI_JOB_WORK, nei_job_work_of(model))

def started(session: Session, model: str) -> bool:      # the small first read is done, with today's part and fields, and changes can be read from there
    state = session.get(SyncState, (SOURCE_TEST, model), populate_existing=True)
    return state is not None and valid_odoo_datetime(state.watermark_write_date) and session.scalar(select(SyncRun.id).where(
        *_all_of(model), SyncRun.status == STATUS_SUCCESS, SyncRun.reconcile_report[START].as_string() == start_of(model)).limit(1)) is not None

def newest(session: Session, model: str) -> SyncRun | None:
    return session.scalar(select(SyncRun).where(*_of(model), SyncRun.status != STATUS_RUNNING).order_by(SyncRun.id.desc()).limit(1))

def last_start(session: Session) -> datetime | None:
    return session.scalar(select(func.max(SyncRun.started_at)).where(SyncRun.source_environment == SOURCE_TEST, SyncRun.model.in_(MODELS)))

def _failures(session: Session, *models: str) -> tuple[int, SyncRun | None]:
    of = SyncRun.source_environment == SOURCE_TEST, SyncRun.model.in_(models), _regular()
    ignored = (STOPPED, "stale_run", *((FULL_READ_OFF,) if len(models) > 1 else ()))      # a list that waits for its full read delays only itself
    good = session.scalar(select(func.max(SyncRun.id)).where(*of, SyncRun.status == STATUS_SUCCESS)) or 0
    bad = list(session.scalars(select(SyncRun).where(*of, SyncRun.id > good, SyncRun.status.in_((STATUS_FAILED, STATUS_PARTIAL)),
                                                     or_(SyncRun.error_code.is_(None), SyncRun.error_code.not_in(ignored)))
                               .order_by(SyncRun.id.desc()).limit(20)))
    return len(bad), (bad[0] if bad else None)

def blocked_by(session: Session, since: datetime | None) -> str | None:
    _, run = _failures(session, *MODELS)
    if run is not None and run.model in START_FILTERS and run.error_code == "access_denied":
        return None                                     # the account may read everything else: only this model waits
    if run is None or run.error_code not in BLOCKING or (since is not None and run.started_at < since):
        return None
    return run.error_code if (run.reconcile_report or {}).get(ORIGIN) == AUTOMATIC else None      # a mistyped key in a manual run stops nothing

def of_other_database(session: Session) -> bool:
    # The first automatic run says where the stored data comes from. Runs without the label are from before the change to this database.
    first = session.scalar(select(SyncRun).where(SyncRun.source_environment == SOURCE_TEST, SyncRun.reconcile_report[ORIGIN].as_string() == AUTOMATIC)
                           .order_by(SyncRun.id).limit(1))
    return first is not None and first.reconcile_report.get(DATABASE) != TEST_DATABASE

def retry_at(session: Session, model: str) -> datetime | None:
    times = []
    for models in (FULL_MODELS, (model,)):              # a failure of the purchase orders alone delays only them
        count, run = _failures(session, *models)
        if run is not None:
            wait = LAST_RETRY if run.error_code in SLOW_RETRY else min(FIRST_RETRY * 2 ** min(count - 1, 10), LAST_RETRY)
            times.append((run.finished_at or run.started_at) + wait)
    return max(times, default=None)


def retry_long_job_at(session: Session, model: str, *, full: bool, kind: str = KIND_OPEN_RECEIPTS) -> datetime | None:
    mine = (*_of(model), SyncRun.mode == MODE_FULL) if full else (*_all_of(model), _kind() == kind)
    good = session.scalar(select(func.max(SyncRun.id)).where(*mine, SyncRun.status == STATUS_SUCCESS)) or 0
    ends = list(session.scalars(select(func.coalesce(SyncRun.finished_at, SyncRun.started_at)).where(
        *mine, SyncRun.id > good, SyncRun.status.in_((STATUS_FAILED, STATUS_PARTIAL)),
        or_(SyncRun.error_code.is_(None), SyncRun.error_code != STOPPED)).order_by(SyncRun.id.desc()).limit(10)))
    first, last = (timedelta(minutes=30), timedelta(hours=6)) if full else (timedelta(minutes=10), timedelta(hours=1))
    return ends[0] + min(first * 2 ** (len(ends) - 1), last) if ends else None


@dataclass(frozen=True)
class SyncStatus:
    state: str
    automatic: bool                                    # polling is switched on, configured and not blocked
    note: str | None                                   # why automatic sync is off, when it is
    last_success_at: datetime | None                   # of the area that is furthest behind
    next_at: datetime | None
    running: str | None                                # the area being read right now
    seen: int
    expected: int | None
    inserted: int
    updated: int
    error: str | None
    stale: bool
    versions: dict[str, int]                           # area -> changes whenever its stored data may have changed


def _live_run(session: Session) -> SyncRun | None:
    return session.scalar(select(SyncRun).join(SyncLease, (SyncLease.model == SyncRun.model) & (SyncLease.run_id == SyncRun.id)
                                               & (SyncLease.source_environment == SyncRun.source_environment))
                          .where(SyncRun.source_environment == SOURCE_TEST, SyncRun.status == STATUS_RUNNING, SyncRun.model.in_(MODELS),
                                 SyncLease.expires_at > db_now(session)).order_by(SyncRun.id.desc()).limit(1))

def _version(session: Session, model: str) -> int:
    done = (*_all_of(model), SyncRun.status != STATUS_RUNNING)
    newest_of = lambda *where: session.scalar(select(func.max(SyncRun.id)).where(*done, *where)) or 0
    first_of = lambda *where: session.scalar(select(func.min(SyncRun.id)).where(*done, *where)) or 0
    changed = newest_of(or_((SyncRun.records_inserted + SyncRun.records_updated) > 0,
                            SyncRun.reconcile_report["removed"].as_integer() > 0,                      # records removed with an approval
                            and_(SyncRun.status == STATUS_SUCCESS, _kind().in_(ADDED_KINDS))))         # an added type now counts as read, even with no order
    good, bad = newest_of(SyncRun.status == STATUS_SUCCESS), newest_of(SyncRun.status != STATUS_SUCCESS)
    # the run with which the syncs began to fail, or to work (again): the cards say so
    turned = first_of(SyncRun.status != STATUS_SUCCESS, SyncRun.id > good) if bad > good else first_of(SyncRun.status == STATUS_SUCCESS, SyncRun.id > bad)
    return max(changed, turned)

def _history_read(session: Session) -> int:              # the status history of a Ready receipt can be read later than the receipt, which itself stays unchanged
    T = PickingReadyTracking
    return int(session.scalar(select(func.sum(T.history_checked_message_id)).where(T.source_environment == SOURCE_TEST, T.last_state == READY_STATE)) or 0)

def versions(session: Session) -> dict[str, int]:
    out = {area: sum(_version(session, model) for model in models) for area, models in AREAS.items()}
    out[RECEIPTS] = (out[RECEIPTS] << 40) + _history_read(session) % (1 << 40)                         # side by side, so that one cannot hide the other
    return out

def last_success(session: Session) -> datetime | None:   # of the area that is furthest behind; None until every one was read completely once
    # A model that starts with a small read of its own does not make the others look unread before that: its card says so.
    at = {m: s.last_success_at if s is not None else None for m, s in ((m, session.get(SyncState, (SOURCE_TEST, m), populate_existing=True)) for m in MODELS)}
    done = [t for m, t in at.items() if t is not None or m not in START_FILTERS]
    return None if any(d is None for d in done) else min(done)

def _area_of(model: str) -> str:
    return next(area for area, models in AREAS.items() if model in models)

def summary(session: Session, settings: AutoSyncSettings, now: datetime, *, since: datetime | None = None) -> SyncStatus:
    oldest_success = last_success(session)
    finished = {m: newest(session, m) for m in MODELS}
    bad = [r for r in finished.values() if r is not None and r.status != STATUS_SUCCESS and r.error_code != STOPPED]
    problem = max(bad, key=lambda r: r.id, default=None)
    run = _live_run(session)
    blocked = blocked_by(session, since) if settings.ready else None
    other = settings.ready and of_other_database(session)
    automatic = settings.ready and blocked is None and not other
    stale = automatic and (oldest_success is None or now - oldest_success > settings.stale_after)
    if run is not None:
        state = SYNCING
    elif problem is not None:
        state = PARTIAL if problem.status == STATUS_PARTIAL else FAILED
    elif oldest_success is None:
        state = NOT_SYNCED
    else:
        state = STALE if stale else SYNCED
    next_at = None
    if automatic and run is None:
        times = []
        for model in MODELS:
            covered, wait = last_covered(session, model), retry_at(session, model)
            if covered is None and not settings.daily_check and (model not in START_FILTERS or oldest_success is None):           # it needs a complete read, and this start makes none
                continue
            due = covered + settings.interval if covered is not None else now
            times.append(max(due, wait) if wait is not None else due)
        next_at = max(min(times), now) if times else None
    recent = _last_poll(session)
    expected = None
    if run is not None and run.mode == MODE_FULL:
        expected = session.scalar(select(SyncRun.records_seen).where(*_of(run.model), SyncRun.status == STATUS_SUCCESS, SyncRun.mode == MODE_FULL)
                                  .order_by(SyncRun.id.desc()).limit(1))
    note = settings.problem if settings.enabled and settings.problem else None if settings.enabled else SWITCHED_OFF
    if automatic and oldest_success is None:
        done = sum(last_covered(session, m) is not None for m in FULL_MODELS)
        note = FIRST_READ_OFF if not settings.daily_check else FIRST_READ_GOES_ON.format(done=done, all=len(FULL_MODELS)) if done and problem is None else None
    if blocked is not None:
        note = MESSAGES.get(blocked, OTHER_MESSAGE) + " Automatic sync has stopped until the backend is restarted with a corrected configuration."
    if other:
        note = OTHER_DATABASE
    return SyncStatus(state=state, automatic=automatic, note=note, last_success_at=oldest_success, next_at=next_at,
                      running=_area_of(run.model) if run is not None else None, seen=run.records_seen if run is not None else 0, expected=expected,
                      inserted=recent[0], updated=recent[1], stale=stale, versions=versions(session),
                      error=None if problem is None else MESSAGES.get(problem.error_code or "limit", OTHER_MESSAGE))

def _last_poll(session: Session) -> tuple[int, int]:
    ids = [session.scalar(select(func.max(SyncRun.id)).where(*_of(m), SyncRun.status == STATUS_SUCCESS, _covers_model())) for m in MODELS]
    row = session.execute(select(func.sum(SyncRun.records_inserted), func.sum(SyncRun.records_updated)).where(
        SyncRun.id.in_([i for i in ids if i is not None]))).one()
    return int(row[0] or 0), int(row[1] or 0)
