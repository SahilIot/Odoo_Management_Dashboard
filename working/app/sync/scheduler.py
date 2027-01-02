# The one automatic Odoo sync of the whole installation. It works only while somebody has the dashboard open.
from __future__ import annotations
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from app.auth.roles import Role
from app.core import log as safe_log
from app.models.sync import SOURCE_TEST, STATUS_FAILED, STATUS_RUNNING, STATUS_SUCCESS, OdooRecord, SyncRun, SyncState
from app.sync import activity, lease, project_status, status
from app.sync.approved_fields import BACKFILL_FILTERS, CLOSED_STATES, JOB_WORK_FILTERS, NEI_JOB_WORK_FILTERS, OPEN_RECEIPT_TYPES, PROJECT, PROJECT_MODELS, RECONCILE_MODELS, START_FILTERS, SYNC_APPROVED_FIELDS, TASK, TASK_STAGE
from app.sync.autosync_settings import AutoSyncSettings
from app.sync.lease import LeaseLost
from app.sync.odoo_https import OdooHttpsHistoryReader, OdooHttpsReader, tls_context
from app.sync.odoo_provider import OdooReadOnlyProvider, valid_odoo_datetime
from app.sync.project_sync import ProjectSync
from app.sync.provider import ProviderError
from app.sync.service import AUTOMATIC, KIND_BACKFILL, KIND_JOB_WORK, KIND_NEI_JOB_WORK, ORIGIN, SyncRefused, SyncResult, SyncService, scope_of

LEADER = "auto-sync"                       # the row in sync_leases that says which worker runs the automatic sync
LEADER_TTL = timedelta(minutes=3)          # longer than one request may take; another worker takes over after this
TICK_SECONDS = 5.0
STOP_WAIT_SECONDS = 10.0
ERROR_PAUSE_SECONDS = 60.0
FULL_AFTER_ARRIVAL = timedelta(minutes=10) # users get fresh data first, then the long full reconciliation starts
MAX_PAGES, MAX_RECORDS = 6000, 300_000
PICKING = "stock.picking"
QUICK, RECHECK, FULL, BACKFILL, START = "changes", "open_receipts", "full", "backfill", "start"
JOB_WORK, NEI_JOB_WORK = "job_work", "job_work_nei"
PROJECT_ROLES = (Role.ADMINISTRATOR.value, Role.MANAGEMENT.value)      # only while one of them is here, and only on their Refresh, are projects read
PROJECT_KINDS = (project_status.LIST, project_status.TASK_START, project_status.TASK_CHANGES, project_status.TASK_CHECK)

@dataclass(frozen=True)
class Job:
    kind: str
    model: str

class _Watched:
    source_environment = "TEST"
    def __init__(self, inner: Any, before: Callable[[], None]):
        self._inner, self._before = inner, before
    def __getattr__(self, name: str) -> Any:
        method = getattr(self._inner, name)

        def call(*args, **kwargs):
            self._before()
            return method(*args, **kwargs)
        return call

def make_readers(settings: AutoSyncSettings) -> tuple[OdooHttpsReader, OdooHttpsHistoryReader]:
    context = None if settings.plain_http else tls_context(settings.ca_file)
    args = (settings.url, settings.database, settings.user_id, settings.api_key)
    options = {"context": context, "allow_http_test": settings.plain_http}
    return OdooHttpsReader(*args, **options), OdooHttpsHistoryReader(*args, **options)

def open_receipt_ids(session: Session) -> list[int]:
    stmt = select(OdooRecord.odoo_id, OdooRecord.data["picking_type_id"]).where(
        OdooRecord.source_environment == SOURCE_TEST, OdooRecord.model == PICKING, OdooRecord.removed_at.is_(None),
        OdooRecord.data["state"].as_string().not_in(CLOSED_STATES)).order_by(OdooRecord.odoo_id)
    return [i for i, t in session.execute(stmt)
            if isinstance(t, list) and len(t) == 2 and isinstance(t[1], str) and t[1].rsplit(": ", 1)[-1].strip() in OPEN_RECEIPT_TYPES]

def _long_job(session: Session, settings: AutoSyncSettings, now: datetime, active: activity.Activity,
              waiting: Callable[[str, bool], bool]) -> tuple[Job, datetime] | None:
    arrived = active.oldest_started_at
    checked = max(filter(None, (status.last_recheck(session, PICKING), status.last_full(session, PICKING)[0])), default=None)
    if (checked is None or now - checked >= settings.open_receipts_interval) and not waiting(PICKING, False):
        return Job(RECHECK, PICKING), (checked + settings.open_receipts_interval if checked is not None else arrived or now)
    if not settings.daily_check or arrived is None or now - arrived < FULL_AFTER_ARRIVAL:
        return None
    for model in status.FULL_MODELS:
        at, scope = status.last_full(session, model)
        outdated = model in RECONCILE_MODELS and scope != scope_of(model, tuple(SYNC_APPROVED_FIELDS[model]))
        if (at is None or outdated or now - at >= settings.full_interval) and not waiting(model, True):
            since = arrived + FULL_AFTER_ARRIVAL
            return Job(FULL, model), (since if at is None or outdated else max(since, at + settings.full_interval))
    return None

def _backfill_job(session: Session, now: datetime) -> Job | None:
    # A few requests for each added type, once; after a failure it waits like the hourly recheck, and only it.
    added = [*((Job(BACKFILL, m), KIND_BACKFILL, status.backfilled) for m in BACKFILL_FILTERS), *((Job(JOB_WORK, m), KIND_JOB_WORK, status.job_work_read) for m in JOB_WORK_FILTERS),
             *((Job(NEI_JOB_WORK, m), KIND_NEI_JOB_WORK, status.nei_job_work_read) for m in NEI_JOB_WORK_FILTERS)]
    for job, kind, done in added:
        if not done(session, job.model):
            wait = status.retry_long_job_at(session, job.model, full=False, kind=kind)
            if wait is None or now >= wait:
                return job
    return None

def _project_job(session: Session, settings: AutoSyncSettings, now: datetime, active: activity.Activity) -> Job | None:
    # Project Stage Aging: its own small reads. After a failure only that kind of read waits. Without migration 0009 there is nothing to do.
    if not project_status.table_ready(session):
        return None
    def due(kind: str, model: str, every: timedelta, *also: str) -> bool:
        done, wait = project_status.last_success(session, model, kind, *also), status.retry_long_job_at(session, model, full=False, kind=kind)
        asked = kind == project_status.TASK_CHANGES and active.refresh_requested_at is not None and (done is None or done < active.refresh_requested_at)
        return (done is None or asked or now - done >= every) and (wait is None or now >= wait)
    lists, hourly = (PROJECT, TASK_STAGE), settings.open_receipts_interval
    for model in lists:
        if project_status.last_success(session, model, project_status.LIST) is None and due(project_status.LIST, model, hourly):
            return Job(project_status.LIST, model)
    if not project_status.started(session):
        return Job(project_status.TASK_START, TASK) if due(project_status.TASK_START, TASK, timedelta(0)) else None
    for model in lists:                                                    # the rare ones first: with a slow Odoo the frequent one would never leave them a turn
        if due(project_status.LIST, model, hourly):
            return Job(project_status.LIST, model)
    if due(project_status.TASK_CHECK, TASK, hourly, project_status.TASK_START):
        return Job(project_status.TASK_CHECK, TASK)
    return Job(project_status.TASK_CHANGES, TASK) if due(project_status.TASK_CHANGES, TASK, settings.interval, project_status.TASK_START) else None

def _last_long_start(session: Session) -> datetime | None:
    return max(filter(None, (status.last_recheck(session, PICKING), *(status.last_full(session, m)[0] for m in status.FULL_MODELS))), default=None)

def next_job(session: Session, settings: AutoSyncSettings, now: datetime, active: activity.Activity) -> Job | None:
    # The other syncs go first. Only when they have left no gap for three intervals do the projects get one turn.
    usual = _usual_job(session, settings, now, active)
    leaders = activity.current_of(session, settings.idle_timeout, PROJECT_ROLES)
    if leaders.count == 0:
        return usual
    since = max(filter(None, (leaders.oldest_started_at, project_status.last_start(session))), default=now)
    if usual is not None and now - since < 3 * settings.interval:
        return usual
    return _project_job(session, settings, now, leaders) or usual

def _usual_job(session: Session, settings: AutoSyncSettings, now: datetime, active: activity.Activity) -> Job | None:
    def waiting(model: str) -> bool:
        wait = status.retry_at(session, model)
        return wait is not None and now < wait

    def waiting_long(model: str, full: bool) -> bool:
        wait = status.retry_long_job_at(session, model, full=full)
        return waiting(model) or (wait is not None and now < wait)

    asked = active.refresh_requested_at
    covers: list[datetime] = []
    turns: list[tuple[datetime, str]] = []                                  # (last covered, model) of the models that are due
    requested = False
    for model in status.MODELS:
        state = session.get(SyncState, (SOURCE_TEST, model), populate_existing=True)
        covered = status.last_covered(session, model)
        newest = status.newest(session, model)
        wanted = asked is not None and (newest is None or newest.started_at < asked) and (covered is None or covered < asked)
        if model in START_FILTERS and not status.started(session, model):  # its small first read; never a full one
            if wanted or not waiting(model):
                return Job(START, model)
            continue
        if not settings.daily_check and (state is None or covered is None or not valid_odoo_datetime(state.watermark_write_date)):
            continue                                                        # it needs a full read: left alone until a start without --no-daily-check
        if state is None or state.watermark_write_date is None or covered is None:
            if wanted or not waiting(model):
                return Job(FULL, model)                                     # never read completely: changes alone are not enough
            continue
        covers.append(covered)
        requested = requested or wanted
        interrupted = newest is not None and newest.error_code == status.STOPPED
        due = now - covered >= settings.interval or interrupted or (newest is not None and newest.status != STATUS_SUCCESS)
        if wanted or (due and not waiting(model)):
            turns.append((covered, model))
    quick = Job(QUICK, min(turns, key=lambda t: t[0])[1]) if turns else None      # the longest-waiting first, so a slow Odoo cannot shut a model out
    if quick is not None and requested:
        return quick
    small = _backfill_job(session, now) if not waiting(PICKING) else None
    if small is not None and (quick is None or min(covers, default=now) > (active.oldest_started_at or now)):       # the usual updates of this visit go first
        return small
    found = _long_job(session, settings, now, active, waiting_long)
    if found is None:
        return quick
    job, since = found
    # Quick jobs go first. Only when a whole round of them has already passed this job over (a slow Odoo leaves no gap) is it its turn.
    passed_over = min(covers, default=now) > max(since, _last_long_start(session) or since)
    return job if quick is None or passed_over else quick

class AutoSync:
    def __init__(self, settings: AutoSyncSettings, session_factory: Callable[[], sessionmaker[Session] | None], *,
                 readers: Callable[[AutoSyncSettings], tuple[Any, Any]] = make_readers,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc), tick_seconds: float = TICK_SECONDS):
        self.settings = settings
        self._factory, self._readers, self._clock, self._tick_seconds = session_factory, readers, clock, tick_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._token: int | None = None                                     # set while this worker is the leader
        self._new_lead = False                                             # it has just become the leader: see _take_over
        self._connection: tuple[Any, Any] | None = None
        self._refusal: str | None = None                                   # a local problem (such as an unreadable CA file)
        self._first_tick: datetime | None = None
        self.started_at = clock()

    # life cycle
    def start(self) -> bool:
        if not self.settings.ready or (self._thread is not None and self._thread.is_alive()):
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="auto-sync", daemon=True)
        self._thread.start()
        safe_log.log_event("sync", 20, "auto_sync_started")
        return True

    @property
    def problem(self) -> str | None:
        return None if self._refusal is None else status.MESSAGES.get(self._refusal, "The Odoo connection settings are not valid.")

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self, timeout: float = STOP_WAIT_SECONDS) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            safe_log.log_event("sync", 20, "auto_sync_stopped")
        self._give_up_lead()

    def _loop(self) -> None:
        while not self._stop.wait(self._tick_seconds):
            try:
                self.tick()
            except Exception as exc:                                       # the text could hold data: only the type is kept
                safe_log.log_event("sync", 40, "auto_sync_error", error_type=safe_log.exception_type(exc))
                self._stop.wait(ERROR_PAUSE_SECONDS)                       # such as a database that is down, or migration 0008 missing

    # one round
    def tick(self) -> SyncResult | None:
        sessions = self._factory()
        if sessions is None or not self.settings.ready or self._refusal is not None:
            return None
        with sessions() as s:
            active = activity.current(s, self.settings.idle_timeout)
            s.rollback()
        if active.count == 0:
            self._first_tick = None
            self._give_up_lead()
            return None
        now = self._clock()
        if self._first_tick is None:
            self._first_tick = now
        if now - self._first_tick < timedelta(seconds=self.settings.initial_delay_seconds) or not self._lead(sessions):
            return None
        if self._new_lead:
            with sessions() as s:
                self._take_over(s)
                s.commit()
            self._new_lead = False
        with sessions() as s:
            if status.blocked_by(s, self.started_at) is not None or status.of_other_database(s):
                return None
            job = next_job(s, self.settings, now, active)
            ids = open_receipt_ids(s) if job is not None and job.kind == RECHECK else []
            s.rollback()
        return self._run(sessions, job, ids) if job is not None else None

    def _run(self, sessions: sessionmaker[Session], job: Job, ids: list[int]) -> SyncResult | None:
        try:
            if self._connection is None:
                self._connection = self._readers(self.settings)
        except ProviderError as exc:
            code = self._refusal = exc.code
            safe_log.log_event("sync", 40, "auto_sync_error", error_code=code)
            return None
        reader, history = self._connection
        check = lambda: self._still_wanted(sessions, job)
        provider = _Watched(OdooReadOnlyProvider(reader), check)
        options = dict(clock=self._clock, page_size=self.settings.batch_size, max_pages=MAX_PAGES, max_records=MAX_RECORDS, history_provider=_Watched(history, check),
                       origin=AUTOMATIC, full_reads=self.settings.daily_check)
        service = ProjectSync(sessions, provider, **options) if job.kind in PROJECT_KINDS else SyncService(sessions, provider, **options)

        def due(s: Session) -> bool:                                       # asked again while the lease row is locked
            again = next_job(s, self.settings, self._clock(), activity.current(s, self.settings.idle_timeout))
            return again == job

        try:
            if job.kind == RECHECK:
                return service.recheck(job.model, ids, due=due)
            if job.kind == BACKFILL:
                return service.backfill(job.model, due=due)
            if job.kind == JOB_WORK:
                return service.read_job_work(job.model, due=due)
            if job.kind == NEI_JOB_WORK:
                return service.read_nei_job_work(job.model, due=due)
            if job.kind == project_status.LIST:
                return service.read_list(job.model, due=due)
            if job.kind == project_status.TASK_START:
                return service.read_start(due=due)
            if job.kind == project_status.TASK_CHANGES:
                return service.read_changes(due=due)
            if job.kind == project_status.TASK_CHECK:
                return service.check_tasks(due=due)
            if job.kind == START:
                return service.read_start(job.model, due=due)
            return service.sync_model(job.model, force_full=job.kind == FULL, reconcile=job.kind == FULL, due=due)
        except SyncRefused:                                                # a manual sync is running, or it has just done this job
            return None

    def _still_wanted(self, sessions: sessionmaker[Session], job: Job) -> None:
        wanted = not self._stop.is_set() and self._lead(sessions)
        if wanted and job.kind == FULL:
            with sessions() as s:
                wanted = activity.current(s, self.settings.idle_timeout).count > 0
                s.rollback()
        if not wanted:
            raise ProviderError(status.STOPPED, "The sync was stopped because it was no longer needed.")

    # leadership
    def _lead(self, sessions: sessionmaker[Session]) -> bool:
        with sessions() as s:
            try:
                if self._token is not None:
                    lease.hold(s, LEADER, self._token, LEADER_TTL)
                else:
                    row = lease.locked_lease(s, LEADER)
                    if not lease.is_free(s, row):
                        s.rollback()
                        return False
                    self._token = lease.take(s, row, 0, LEADER_TTL)
                    self._new_lead = True
                s.commit()
                return True
            except LeaseLost:
                s.rollback()
                self._token = None
                return False

    def _take_over(self, s: Session) -> None:
        # Only the leader starts automatic syncs. One that is still marked as running when the lead changes was left by a backend that was
        # killed, so it is ended here instead of blocking everybody until its lease runs out. Manual syncs are never touched.
        for model in (*status.MODELS, *PROJECT_MODELS):
            held = lease.locked_lease(s, model)
            run = s.get(SyncRun, held.run_id) if held.run_id is not None else None
            if run is None or run.status != STATUS_RUNNING or (run.reconcile_report or {}).get(ORIGIN) != AUTOMATIC:
                continue
            run.status, run.finished_at, run.error_code = STATUS_FAILED, self._clock(), status.STOPPED
            run.error_message = "The backend ended during this sync."
            lease.release(held)                                            # should that backend still live, its next write is refused

    def _give_up_lead(self) -> None:
        sessions = self._factory() if self._token is not None else None
        if sessions is None:
            return
        try:
            with sessions() as s:
                lease.release(lease.hold(s, LEADER, self._token, LEADER_TTL))
                s.commit()
        except LeaseLost:
            pass
        except Exception as exc:
            safe_log.log_event("sync", 30, "auto_sync_error", error_type=safe_log.exception_type(exc))
        self._token = None
