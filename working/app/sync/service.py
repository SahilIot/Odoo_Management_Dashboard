# Central Odoo Sync service -> connect provider, approved-feild security rules, db models, sync tracking and ready/incoming OC tracking
from __future__ import annotations
import hashlib
import json
import math
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Mapping
from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from app.core import log as safe_log
from app.models.sync import (MODE_FULL, MODE_INCREMENTAL, SOURCE_TEST, STATUS_FAILED, STATUS_PARTIAL,
                             STATUS_RUNNING, STATUS_SUCCESS, OdooFieldCatalog, OdooRecord, SyncRun, SyncState)
from app.sync import alert_coverage, alert_tracking, lease, ready_history, ready_tracking
from app.sync import reconcile as reconciliation
from app.sync.approved_fields import (BACKFILL_FILTERS, JOB_WORK_FILTERS, NEI_JOB_WORK_FILTERS, RECONCILE_MODELS, SCOPE_FILTERS, START_FILTERS, SYNC_APPROVED_FIELDS as APPROVED_FIELDS, SYNC_ID_AND_NAME_ONLY,
                                      SYNC_MODELS as ALLOWED_MODELS)
from app.sync.lease import LeaseLost
from app.sync.reconcile import Approval
from app.sync.odoo_provider import valid_odoo_datetime, validate_approved_fields, validate_backfill_fields
from app.sync.autosync_settings import TEST_DATABASE
from app.sync.provider import ProviderError, RecordProvider

ODOO_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

KIND, KIND_OPEN_RECEIPTS = "kind", "open_receipts"      # label of an hourly recheck, kept in the run's report
KIND_BACKFILL = "backfill"                             # label of the one-time read of one added operation type
BACKFILL = "backfilled"                                # which added type a run has read completely: that read itself, or any full read after it
KIND_JOB_WORK = "job_work"                             # label of the same kind of read for NEM Job Work Out, which takes only the open transfers
JOB_WORK = "job_work_read"                             # like BACKFILL: every complete read that has covered that type says so
KIND_NEI_JOB_WORK, NEI_JOB_WORK = "job_work_nei", "job_work_nei_read"      # both again, for NEI Job Work Out
ADDED_KINDS = (KIND_BACKFILL, KIND_JOB_WORK, KIND_NEI_JOB_WORK)           # the reads of operation types that were added later
MAX_BACKFILL_RECORDS = 5_000                           # far more than the type holds; a larger answer means the filter is not what was approved
KIND_START = "start"                                   # label of the small first read of a model in START_FILTERS
START = "started"                                      # which part and fields that read covered
MAX_START_RECORDS = 20_000                             # far more than are open at a time
FULL_READ_OFF = "full_read_off"                        # error of a list that needs a full read during a start with --no-daily-check
DATABASE = "database"                                  # label: the Odoo database an automatic run has read
ORIGIN, AUTOMATIC = "origin", "automatic"              # label of the runs the scheduler started; manual runs have none
SCOPE = "scope"                                        # which filter and fields a full pass covered, kept in the run's report

class SyncRefused(Exception):
    pass

class SyncNotDue(SyncRefused):
    """Another worker or a manual run already did this job; found while holding the lease row, so nothing was started."""

def scope_of(model: str, fields: tuple[str, ...]) -> str:
    return hashlib.sha256(json.dumps([SCOPE_FILTERS.get(model, []), list(fields)]).encode()).hexdigest()[:16]

def backfill_of(model: str) -> str:
    return hashlib.sha256(json.dumps(BACKFILL_FILTERS[model]).encode()).hexdigest()[:16]

def job_work_of(model: str) -> str:
    return hashlib.sha256(json.dumps(JOB_WORK_FILTERS[model]).encode()).hexdigest()[:16]

def nei_job_work_of(model: str) -> str:
    return hashlib.sha256(json.dumps(NEI_JOB_WORK_FILTERS[model]).encode()).hexdigest()[:16]

def start_of(model: str) -> str:
    return hashlib.sha256(json.dumps([START_FILTERS[model], list(APPROVED_FIELDS[model])]).encode()).hexdigest()[:16]

def shifted(odoo_time: str, by: timedelta) -> str:
    return (datetime.strptime(odoo_time, ODOO_DATE_FORMAT) + by).strftime(ODOO_DATE_FORMAT)

def _same(field: str, old, new, relations: Mapping[str, str]) -> bool:
    if field in relations and isinstance(old, list) and isinstance(new, list):
        return old[:1] == new[:1]                      # a renamed supplier is not a changed receipt
    return old == new

@dataclass(frozen=True)
class SyncResult:
    run_id: int
    model: str
    mode: str
    status: str
    pages_fetched: int
    records_seen: int
    records_inserted: int
    records_updated: int
    error_code: str | None = None
    error_message: str | None = None
    history: "ready_history.HistoryReport | None" = None     # Ready history step of a stock.picking sync (counts only)

def _utcnow() -> datetime:
    return datetime.now(timezone.utc)

def _upsert(session: Session, values: list[dict]) -> None:
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        insert = postgresql.insert
    elif dialect == "sqlite":  # isolated unit tests only
        insert = sqlite.insert
    else:
        raise SyncRefused("Unsupported database dialect.")
    stmt = insert(OdooRecord)
    stmt = stmt.on_conflict_do_update(
        index_elements=["source_environment", "model", "odoo_id"],
        set_={"data": stmt.excluded.data, "odoo_write_date": stmt.excluded.odoo_write_date,
              "last_synced_at": stmt.excluded.last_synced_at, "last_run_id": stmt.excluded.last_run_id,
              "removed_at": None, "removal_reason": None})
    session.execute(stmt, values)
# Main Sync Controller
class SyncService:
    def __init__(self, session_factory: sessionmaker[Session], provider: RecordProvider, *,
                 approved_fields: Mapping[str, tuple[str, ...]] | None = None,
                 clock: Callable[[], datetime] = _utcnow, page_size: int = 200, max_pages: int = 200,
                 max_records: int = 50_000, stale_after: timedelta = timedelta(hours=1),
                 overlap: timedelta = timedelta(minutes=10), history_provider: "ready_history.HistoryProvider | None" = None,
                 origin: str | None = None, full_reads: bool = True):
        if provider.source_environment != SOURCE_TEST:
            raise SyncRefused("Only the TEST source environment is supported. Production is refused.")
        self._sf, self._provider, self._clock = session_factory, provider, clock
        self._approved = approved_fields if approved_fields is not None else APPROVED_FIELDS
        self._page_size, self._max_pages, self._max_records = page_size, max_pages, max_records
        self._stale_after, self._overlap = stale_after, overlap
        self._history = history_provider
        self._full_reads = full_reads                                  # false: this service never reads a whole list, whatever the reason
        self._label = {ORIGIN: origin, **({DATABASE: TEST_DATABASE} if origin == AUTOMATIC else {})} if origin is not None else {}
        self._tokens: dict[int, tuple[str, int]] = {}                  # run id -> (model, fencing token)
        self._unclean: set[int] = set()                                # runs whose pagination looked wrong
        self._watermarks: dict[int, str] = {}                          # run id -> the time to save if the run succeeds
        self._unmarked: Counter = Counter()                            # recheck: field -> values that changed without a new write_date

    def _fence(self, s: Session, run_id: int):
        model, token = self._tokens[run_id]
        return lease.hold(s, model, token)

    def _heartbeat(self, run_id: int) -> None:
        with self._sf() as s:
            self._fence(s, run_id)
            s.commit()

    # run bookkeeping 
    def _start_run(self, model: str, mode: str, due: Callable[[Session], bool] | None = None, label: dict | None = None) -> int:
        now = self._clock()
        with self._sf() as s:
            held = lease.locked_lease(s, model)
            if not lease.is_free(s, held):
                raise SyncRefused("A sync for this model is already running.")
            if due is not None and not due(s):                          # decided while the lease row is locked: two workers cannot both say yes
                raise SyncNotDue("This sync is no longer due.")
            stale = [SyncRun.started_at < now - self._stale_after]      # a run that never had a lease
            if held.run_id is not None:
                stale.append(SyncRun.id == held.run_id)                  # its lease expired: take over
            s.execute(update(SyncRun).where(
                SyncRun.source_environment == SOURCE_TEST, SyncRun.model == model,
                SyncRun.status == STATUS_RUNNING, or_(*stale)
            ).values(status=STATUS_FAILED, finished_at=now, error_code="stale_run",
                     error_message="The run did not finish and was marked failed."))
            run = SyncRun(source_environment=SOURCE_TEST, model=model, mode=mode, status=STATUS_RUNNING,
                          started_at=now, reconcile_report={**self._label, **(label or {})} or None)
            s.add(run)
            try:
                s.flush()
                token = lease.take(s, held, run.id)
                s.commit()
            except IntegrityError:
                s.rollback()
                raise SyncRefused("A sync for this model is already running.") from None
            self._tokens[run.id] = (model, token)
            return run.id

    def _finish_in(self, s: Session, run_id: int, model: str, status: str, counts: dict, code: str | None = None,
                   message: str | None = None, covers_model: bool = True) -> None:
        now = self._clock()
        held = self._fence(s, run_id)
        s.execute(update(SyncRun).where(SyncRun.id == run_id).values(
            status=status, finished_at=now, error_code=code, error_message=message, **counts))
        state = s.get(SyncState, (SOURCE_TEST, model)) or SyncState(source_environment=SOURCE_TEST, model=model)
        state.last_attempt_at, state.last_error_code = now, code
        if status in (STATUS_SUCCESS,) and covers_model:
            state.last_success_at = now
            if run_id in self._watermarks:                             # only here: a run that did not complete never moves it
                state.watermark_write_date, state.watermark_id = self._watermarks.pop(run_id), 0
        s.merge(state)
        lease.release(held)

    def _finish_run(self, run_id: int, model: str, status: str, counts: dict, code: str | None = None,
                    message: str | None = None) -> None:
        with self._sf() as s:
            self._finish_in(s, run_id, model, status, counts, code, message)
            s.commit()

    #  main entry point 
    def sync_model(self, model: str, *, force_full: bool = False, reconcile: bool = False,
                   approval: Approval | None = None, due: Callable[[Session], bool] | None = None) -> SyncResult:
        if model not in ALLOWED_MODELS:
            raise SyncRefused("This model is not on the read-only allowlist.")
        with self._sf() as s:
            state = s.get(SyncState, (SOURCE_TEST, model))
            wm = state.watermark_write_date if state and valid_odoo_datetime(state.watermark_write_date) else None
        mode = MODE_INCREMENTAL if (wm and not force_full) else MODE_FULL
        never_full = model in START_FILTERS and self._label.get(ORIGIN) == AUTOMATIC
        if mode == MODE_FULL and (never_full or not self._full_reads):
            raise SyncRefused("Full reads are switched off.")
        t0 = time.perf_counter()
        run_id = self._start_run(model, mode, due)
        safe_log.log_event("sync", 20, "sync_started", model=model, mode=mode, run_id=run_id)
        counts = {"pages_fetched": 0, "records_seen": 0, "records_inserted": 0, "records_updated": 0}
        try:
            fields = tuple(self._approved.get(model, ()))
            if not fields:
                raise ProviderError("no_approved_fields", "No fields are approved for this model yet.")
            catalog = self._provider.discover_fields(model)
            validate_approved_fields(model, fields, catalog)
            self._store_catalog(run_id, model, catalog)
            if mode == MODE_INCREMENTAL and not (catalog.get("write_date") and catalog["write_date"].type == "datetime"):
                if never_full or not self._full_reads:
                    raise ProviderError(FULL_READ_OFF, "This list needs a full read, and full reads are switched off.")
                mode, wm = MODE_FULL, None  # no reliable modification timestamp: fall back to a full pass
            status = self._run_pages(run_id, model, fields, mode, wm, counts, catalog)
            report = None
            if reconcile and status == STATUS_SUCCESS and mode == MODE_FULL and model in RECONCILE_MODELS:
                report = reconciliation.inspect(self._sf, self._provider, model, run_id, counts["records_seen"],
                                                run_id not in self._unclean, catalog,
                                                lambda: self._heartbeat(run_id))
            history = None
            if self._history is not None and model == ready_tracking.PICKING and status == STATUS_SUCCESS:
                # network reads only, under this run's lease; what was read is written by _close_run's one fenced transaction
                history = ready_history.collect(self._sf, self._history, run_id, lambda: self._heartbeat(run_id), self._clock)
            self._close_run(run_id, model, mode, status, counts, report,
                            approval if approval is not None and approval.model == model else None, history,
                            scope=scope_of(model, fields) if mode == MODE_FULL and model in RECONCILE_MODELS else None)
            return self._finished(run_id, model, mode, status, counts, history, t0)
        except Exception as exc:
            return self._stopped(run_id, model, mode, counts, exc, t0)

    def recheck(self, model: str, ids: list[int], *, due: Callable[[Session], bool] | None = None) -> SyncResult:
        t0 = time.perf_counter()
        label = {KIND: KIND_OPEN_RECEIPTS}
        run_id = self._start_run(model, MODE_INCREMENTAL, due, label)
        safe_log.log_event("sync", 20, "sync_started", model=model, mode=MODE_INCREMENTAL, run_id=run_id)
        counts = {"pages_fetched": 0, "records_seen": 0, "records_inserted": 0, "records_updated": 0}
        self._unmarked.clear()
        try:
            fields = tuple(self._approved.get(model, ()))
            catalog = self._provider.discover_fields(model)
            validate_approved_fields(model, fields, catalog)
            for start in range(0, len(ids), self._page_size):
                rows = self._provider.fetch_by_ids(model, fields, ids[start:start + self._page_size])
                counts["pages_fetched"] += 1
                if rows:
                    self._store_page(run_id, model, fields, rows, counts, only_changes=True, find_unmarked=True)
                else:
                    self._heartbeat(run_id)
            history = None
            if self._history is not None and model == ready_tracking.PICKING:
                history = ready_history.collect(self._sf, self._history, None, lambda: self._heartbeat(run_id), self._clock)
            label = {**label, "checked": len(ids), "not_returned": len(ids) - counts["records_seen"], "unmarked": dict(self._unmarked)}
            self._close_run(run_id, model, MODE_INCREMENTAL, STATUS_SUCCESS, counts, None, None, history, label=label)
            return self._finished(run_id, model, MODE_INCREMENTAL, STATUS_SUCCESS, counts, history, t0)
        except Exception as exc:
            return self._stopped(run_id, model, MODE_INCREMENTAL, counts, exc, t0)

    def backfill(self, model: str, *, due: Callable[[Session], bool] | None = None) -> SyncResult:
        """Reads the one added operation type from the beginning. It moves no saved time and counts as no other kind of sync."""
        return self._read_type(model, KIND_BACKFILL, BACKFILL, backfill_of, "fetch_backfill", due)

    def read_job_work(self, model: str, *, due: Callable[[Session], bool] | None = None) -> SyncResult:
        return self._read_type(model, KIND_JOB_WORK, JOB_WORK, job_work_of, "fetch_job_work", due, with_history=True)

    def read_nei_job_work(self, model: str, *, due: Callable[[Session], bool] | None = None) -> SyncResult:
        return self._read_type(model, KIND_NEI_JOB_WORK, NEI_JOB_WORK, nei_job_work_of, "fetch_nei_job_work", due, with_history=True)

    def _read_type(self, model: str, kind: str, marker: str, part_of: Callable[[str], str], fetch: str, due: Callable[[Session], bool] | None,
                   with_history: bool = False) -> SyncResult:
        t0 = time.perf_counter()
        label = {KIND: kind}
        run_id = self._start_run(model, MODE_INCREMENTAL, due, label)
        safe_log.log_event("sync", 20, "sync_started", model=model, mode=MODE_INCREMENTAL, run_id=run_id)
        counts = {"pages_fetched": 0, "records_seen": 0, "records_inserted": 0, "records_updated": 0}
        try:
            fields = tuple(self._approved.get(model, ()))
            catalog = self._provider.discover_fields(model)
            validate_approved_fields(model, fields, catalog)
            validate_backfill_fields(model, catalog)
            self._small_read(run_id, model, fields, getattr(self._provider, fetch), MAX_BACKFILL_RECORDS, counts)
            history = None
            if with_history and self._history is not None:
                history = ready_history.collect(self._sf, self._history, run_id, lambda: self._heartbeat(run_id), self._clock)
            self._close_run(run_id, model, MODE_INCREMENTAL, STATUS_SUCCESS, counts, None, None, history, label={**label, marker: part_of(model)})
            return self._finished(run_id, model, MODE_INCREMENTAL, STATUS_SUCCESS, counts, history, t0)
        except Exception as exc:
            return self._stopped(run_id, model, MODE_INCREMENTAL, counts, exc, t0)

    def read_start(self, model: str, *, due: Callable[[Session], bool] | None = None) -> SyncResult:
        t0 = time.perf_counter()
        label = {KIND: KIND_START}
        run_id = self._start_run(model, MODE_INCREMENTAL, due, label)
        safe_log.log_event("sync", 20, "sync_started", model=model, mode=MODE_INCREMENTAL, run_id=run_id)
        counts = {"pages_fetched": 0, "records_seen": 0, "records_inserted": 0, "records_updated": 0}
        try:
            fields = tuple(self._approved.get(model, ()))
            catalog = self._provider.discover_fields(model)
            validate_approved_fields(model, fields, catalog)
            self._store_catalog(run_id, model, catalog)
            began, fallback = time.monotonic(), (self._clock() - self._overlap).astimezone(timezone.utc).strftime(ODOO_DATE_FORMAT)
            newest = self._small_read(run_id, model, fields, self._provider.fetch_start, MAX_START_RECORDS, counts)
            with self._sf() as s:
                state = s.get(SyncState, (SOURCE_TEST, model))
                known = state is not None and valid_odoo_datetime(state.watermark_write_date)
            if not known:                                              # an earlier time stays: records that left the part since then are still to be read
                self._watermarks[run_id] = shifted(newest, -timedelta(seconds=math.ceil(time.monotonic() - began))) if newest else fallback
            self._close_run(run_id, model, MODE_INCREMENTAL, STATUS_SUCCESS, counts, None, None, label={**label, START: start_of(model)}, covers_model=True)
            return self._finished(run_id, model, MODE_INCREMENTAL, STATUS_SUCCESS, counts, None, t0)
        except Exception as exc:
            return self._stopped(run_id, model, MODE_INCREMENTAL, counts, exc, t0)

    def _small_read(self, run_id: int, model: str, fields: tuple[str, ...], fetch: Callable, most: int, counts: dict) -> str:
        # Every page of a small fixed part of a model; returns the newest modification time it holds.
        after_id, more, newest = 0, True, ""
        while more:
            if counts["records_seen"] >= most:
                raise ProviderError("limit", "There are more records than this small read may take.")
            page = fetch(model, fields, after_id=after_id, limit=self._page_size)
            counts["pages_fetched"] += 1
            ids, more = [r["id"] for r in page.records], page.has_more
            if any(a >= b for a, b in zip([after_id] + ids, ids)) or (more and not ids):
                raise ProviderError("bad_response", "The records did not arrive in order.")
            newest = max([newest, *(r["write_date"] for r in page.records if valid_odoo_datetime(r.get("write_date")))])
            if ids:
                self._store_page(run_id, model, fields, page.records, counts, only_changes=True)
                after_id = ids[-1]
            else:
                self._heartbeat(run_id)
        return newest

    def _finished(self, run_id, model, mode, status, counts, history, t0) -> SyncResult:
        safe_log.log_event("sync", 20 if status == STATUS_SUCCESS else 30, "sync_finished", model=model, mode=mode,
                           run_id=run_id, status=status, pages=counts["pages_fetched"], seen=counts["records_seen"],
                           inserted=counts["records_inserted"], updated=counts["records_updated"],
                           duration_ms=safe_log.elapsed_ms(t0))
        return SyncResult(run_id, model, mode, status, **counts, history=history)

    def _stopped(self, run_id, model, mode, counts, exc: Exception, t0) -> SyncResult:
        self._watermarks.pop(run_id, None)
        if isinstance(exc, LeaseLost):
            return self._superseded(run_id, model, mode, counts)
        if isinstance(exc, ProviderError):
            return self._fail(run_id, model, mode, counts, exc.code, exc.message, t0)
        if isinstance(exc, SQLAlchemyError):
            return self._fail(run_id, model, mode, counts, "database_error", "A database error occurred.", t0,
                              safe_log.exception_type(exc))
        # message deliberately omits exception text (could hold secrets)
        return self._fail(run_id, model, mode, counts, "internal_error", f"Unexpected {type(exc).__name__}.", t0,
                          safe_log.exception_type(exc))

    def _close_run(self, run_id: int, model: str, mode: str, status: str, counts: dict, report: dict | None,
                   approval: Approval | None, history: "ready_history.HistoryReport | None" = None, *, scope: str | None = None,
                   label: dict | None = None, covers_model: bool | None = None) -> None:
        with self._sf() as s:
            try:
                self._fence(s, run_id)
                if report is not None:
                    run = s.get(SyncRun, run_id)
                    reconciliation.record_outcome(s, run, report, approval, self._clock())
                    s.flush()
                run = s.get(SyncRun, run_id)
                extra = {**self._label, **(label or {}), **({SCOPE: scope} if scope is not None and status == STATUS_SUCCESS else {})}
                if SCOPE in extra and model in BACKFILL_FILTERS:                # a complete full read has read the added type as well
                    extra[BACKFILL] = backfill_of(model)
                if SCOPE in extra and model in JOB_WORK_FILTERS:
                    extra[JOB_WORK] = job_work_of(model)
                if SCOPE in extra and model in NEI_JOB_WORK_FILTERS:
                    extra[NEI_JOB_WORK] = nei_job_work_of(model)
                if extra:
                    run.reconcile_report = {**(run.reconcile_report or {}), **extra}
                # only after a COMPLETE successful pass: failed or partial runs never touch tracking. A pass updates only
                # what it returned, so a record that was not returned keeps its history.
                seen_by = run_id
                if status == STATUS_SUCCESS and model == ready_tracking.PICKING:
                    ready_tracking.observe(s, self._clock(), run_id=seen_by)
                    if history is not None:
                        ready_history.apply(s, history, self._clock())
                if status == STATUS_SUCCESS and model == alert_tracking.ALERT:
                    alert_tracking.observe(s, self._clock(), run_id=seen_by)
                    if mode == MODE_FULL:
                        alert_coverage.record(s, run_id)
                more = self._observe(s, run_id, model, status)
                if more:
                    run.reconcile_report = {**(run.reconcile_report or {}), **more}
                s.flush()
                self._finish_in(s, run_id, model, status, counts, covers_model=label is None if covers_model is None else covers_model)
                s.commit()
            except Exception:
                s.rollback()
                raise

    def _observe(self, s: Session, run_id: int, model: str, status: str) -> dict:      # for syncs that build on this one: part of the last transaction of a run
        return {}

    def _fail(self, run_id, model, mode, counts, code, message, t0=None, error_type=None) -> SyncResult:
        try:
            self._finish_run(run_id, model, STATUS_FAILED, counts, code, message)
        except LeaseLost:
            return self._superseded(run_id, model, mode, counts)
        safe_log.log_event("sync", 40, "sync_failed", model=model, mode=mode, run_id=run_id, error_code=code,
                           error_type=error_type, pages=counts["pages_fetched"], seen=counts["records_seen"],
                           inserted=counts["records_inserted"], updated=counts["records_updated"],
                           duration_ms=safe_log.elapsed_ms(t0) if t0 is not None else None)
        return SyncResult(run_id, model, mode, STATUS_FAILED, **counts, error_code=code, error_message=message)

    def _superseded(self, run_id, model, mode, counts) -> SyncResult:
        message = "Another sync took over this model; this one stopped without writing."
        safe_log.log_event("sync", 40, "sync_failed", model=model, mode=mode, run_id=run_id, error_code="lease_lost")
        return SyncResult(run_id, model, mode, STATUS_FAILED, **counts, error_code="lease_lost", error_message=message)

    def _store_catalog(self, run_id: int, model: str, catalog) -> None:
        now = self._clock()
        with self._sf() as s:
            self._fence(s, run_id)
            s.execute(delete(OdooFieldCatalog).where(OdooFieldCatalog.source_environment == SOURCE_TEST,
                                                     OdooFieldCatalog.model == model))
            s.add_all(OdooFieldCatalog(source_environment=SOURCE_TEST, model=model, field_name=f.name,
                                       field_type=f.type, label=(f.label or None) and f.label[:256],
                                       relation=f.relation, stored=f.stored, discovered_at=now)
                      for f in catalog.values())
            s.commit()

    def _run_pages(self, run_id, model, fields, mode, wm, counts, catalog) -> str:
        incremental = mode == MODE_INCREMENTAL
        began = time.monotonic()
        fallback = (self._clock() - self._overlap).astimezone(timezone.utc).strftime(ODOO_DATE_FORMAT)
        since = shifted(wm, -self._overlap) if incremental else None   # the overlap finds changes that Odoo committed late
        after_id: int | None = None
        newest = ""
        while True:
            if counts["pages_fetched"] >= self._max_pages or counts["records_seen"] >= self._max_records:
                return STATUS_PARTIAL
            page = self._provider.fetch_page(model, fields, after_id=after_id, after_write_date=since,
                                             incremental=incremental, limit=self._page_size)
            counts["pages_fetched"] += 1
            ids = [r["id"] for r in page.records]
            ascending = all(a < b for a, b in zip([after_id or 0] + ids, ids))
            if not ascending or (page.has_more and not ids):     # anything but strictly ascending ids makes the pass untrustworthy
                if incremental:
                    raise ProviderError("bad_response", "The records did not arrive in order.")
                self._unclean.add(run_id)
            for row in page.records:
                changed = row.get("write_date")
                if valid_odoo_datetime(changed):
                    newest = max(newest, changed)
                elif incremental:
                    raise ProviderError("bad_response", "A record is missing its modification time.")
            if page.records:
                self._store_page(run_id, model, fields, page.records, counts, only_changes=incremental)
                after_id = ids[-1]
            if not page.has_more or not page.records:
                break
        # The next start: the newest time Odoo itself reported, less the duration of this pass, because a record that was read early
        # may have changed while later ones were still being read. This does not depend on the clock of this computer.
        if newest:
            reached = shifted(newest, -timedelta(seconds=math.ceil(time.monotonic() - began)))
            self._watermarks[run_id] = max(wm, reached) if incremental else reached
        elif not incremental and catalog.get("write_date") and catalog["write_date"].type == "datetime":
            self._watermarks[run_id] = fallback
        return STATUS_SUCCESS

    def _store_page(self, run_id, model, fields, rows, counts, *, only_changes: bool = False, find_unmarked: bool = False) -> None:
        now = self._clock()
        ids = [r["id"] for r in rows]
        relations = SYNC_ID_AND_NAME_ONLY.get(model, {})
        with self._sf() as s:
            try:
                self._fence(s, run_id)
                wanted = (OdooRecord.source_environment == SOURCE_TEST, OdooRecord.model == model, OdooRecord.odoo_id.in_(ids))
                if only_changes:
                    existing = {i: (data, removed) for i, data, removed in s.execute(
                        select(OdooRecord.odoo_id, OdooRecord.data, OdooRecord.removed_at).where(*wanted))}
                else:
                    existing = dict.fromkeys(s.scalars(select(OdooRecord.odoo_id).where(*wanted)))
                values, unchanged = {}, set()
                for r in rows:  # approved fields only; duplicate ids within a page collapse to the last copy
                    wd = r.get("write_date")
                    data = {f: r.get(f) for f in fields}
                    values[r["id"]] = {
                        "source_environment": SOURCE_TEST, "model": model, "odoo_id": r["id"], "data": data,
                        "odoo_write_date": wd if isinstance(wd, str) else None,
                        "first_seen_at": now, "last_synced_at": now, "last_run_id": run_id}
                    if only_changes and r["id"] in existing:
                        old, removed = existing[r["id"]]
                        if old == data and removed is None:
                            unchanged.add(r["id"])
                        elif find_unmarked and isinstance(old, dict) and old.get("write_date") == data.get("write_date"):
                            self._unmarked.update(f for f in fields if f in old and not _same(f, old[f], data[f], relations))
                _upsert(s, list(values.values()))
                new = len(set(ids) - set(existing))
                counts["records_seen"] += len(values)
                counts["records_inserted"] += new
                counts["records_updated"] += len(values) - new - len(unchanged)
                s.execute(update(SyncRun).where(SyncRun.id == run_id).values(**counts))        # live progress
                s.commit()
            except Exception:
                s.rollback()
                raise
