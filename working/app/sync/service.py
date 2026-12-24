# Central Odoo Sync service -> connect provider, approved-feild security rules, db models, sync tracking and ready/incoming OC tracking
from __future__ import annotations
import time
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
from app.sync.approved_fields import RECONCILE_MODELS, SYNC_APPROVED_FIELDS as APPROVED_FIELDS, SYNC_MODELS as ALLOWED_MODELS
from app.sync.lease import LeaseLost
from app.sync.reconcile import Approval
from app.sync.odoo_provider import validate_approved_fields
from app.sync.provider import ProviderError, RecordProvider

ODOO_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

class SyncRefused(Exception):
    pass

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
                 overlap: timedelta = timedelta(minutes=10), history_provider: "ready_history.HistoryProvider | None" = None):
        if provider.source_environment != SOURCE_TEST:
            raise SyncRefused("Only the TEST source environment is supported. Production is refused.")
        self._sf, self._provider, self._clock = session_factory, provider, clock
        self._approved = approved_fields if approved_fields is not None else APPROVED_FIELDS
        self._page_size, self._max_pages, self._max_records = page_size, max_pages, max_records
        self._stale_after, self._overlap = stale_after, overlap
        self._history = history_provider
        self._tokens: dict[int, tuple[str, int]] = {}                  # run id -> (model, fencing token)
        self._unclean: set[int] = set()                                # runs whose pagination looked wrong

    def _fence(self, s: Session, run_id: int):
        model, token = self._tokens[run_id]
        return lease.hold(s, model, token)

    def _heartbeat(self, run_id: int) -> None:
        with self._sf() as s:
            self._fence(s, run_id)
            s.commit()

    # run bookkeeping 
    def _start_run(self, model: str, mode: str) -> int:
        now = self._clock()
        with self._sf() as s:
            held = lease.locked_lease(s, model)
            if not lease.is_free(s, held):
                raise SyncRefused("A sync for this model is already running.")
            stale = [SyncRun.started_at < now - self._stale_after]      # a run that never had a lease
            if held.run_id is not None:
                stale.append(SyncRun.id == held.run_id)                  # its lease expired: take over
            s.execute(update(SyncRun).where(
                SyncRun.source_environment == SOURCE_TEST, SyncRun.model == model,
                SyncRun.status == STATUS_RUNNING, or_(*stale)
            ).values(status=STATUS_FAILED, finished_at=now, error_code="stale_run",
                     error_message="The run did not finish and was marked failed."))
            run = SyncRun(source_environment=SOURCE_TEST, model=model, mode=mode, status=STATUS_RUNNING,
                          started_at=now)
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
                   message: str | None = None) -> None:
        now = self._clock()
        held = self._fence(s, run_id)
        s.execute(update(SyncRun).where(SyncRun.id == run_id).values(
            status=status, finished_at=now, error_code=code, error_message=message, **counts))
        state = s.get(SyncState, (SOURCE_TEST, model)) or SyncState(source_environment=SOURCE_TEST, model=model)
        state.last_attempt_at, state.last_error_code = now, code
        if status in (STATUS_SUCCESS,):
            state.last_success_at = now
        s.merge(state)
        lease.release(held)

    def _finish_run(self, run_id: int, model: str, status: str, counts: dict, code: str | None = None,
                    message: str | None = None) -> None:
        with self._sf() as s:
            self._finish_in(s, run_id, model, status, counts, code, message)
            s.commit()

    #  main entry point 
    def sync_model(self, model: str, *, force_full: bool = False, reconcile: bool = False,
                   approval: Approval | None = None) -> SyncResult:
        if model not in ALLOWED_MODELS:
            raise SyncRefused("This model is not on the read-only allowlist.")
        with self._sf() as s:
            state = s.get(SyncState, (SOURCE_TEST, model))
            wm = (state.watermark_write_date, state.watermark_id or 0) if state and state.watermark_write_date else None
        mode = MODE_INCREMENTAL if (wm and not force_full) else MODE_FULL
        t0 = time.perf_counter()
        run_id = self._start_run(model, mode)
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
                history = ready_history.collect(self._sf, self._history, run_id if mode == MODE_FULL else None,
                                                lambda: self._heartbeat(run_id), self._clock)
            self._close_run(run_id, model, mode, status, counts, report,
                            approval if approval is not None and approval.model == model else None, history)
            safe_log.log_event("sync", 20 if status == STATUS_SUCCESS else 30, "sync_finished", model=model, mode=mode,
                               run_id=run_id, status=status, pages=counts["pages_fetched"], seen=counts["records_seen"],
                               inserted=counts["records_inserted"], updated=counts["records_updated"],
                               duration_ms=safe_log.elapsed_ms(t0))
            return SyncResult(run_id, model, mode, status, **counts, history=history)
        except LeaseLost:
            return self._superseded(run_id, model, mode, counts)
        except ProviderError as exc:
            return self._fail(run_id, model, mode, counts, exc.code, exc.message, t0)
        except SQLAlchemyError as exc:
            return self._fail(run_id, model, mode, counts, "database_error", "A database error occurred.", t0,
                              safe_log.exception_type(exc))
        except Exception as exc:  # message deliberately omits exception text (could hold secrets)
            return self._fail(run_id, model, mode, counts, "internal_error", f"Unexpected {type(exc).__name__}.", t0,
                              safe_log.exception_type(exc))

    def _close_run(self, run_id: int, model: str, mode: str, status: str, counts: dict, report: dict | None,
                   approval: Approval | None, history: "ready_history.HistoryReport | None" = None) -> None:
        """One fenced transaction: tracking, removals, run status. All of it happens, or none of it."""
        with self._sf() as s:
            try:
                self._fence(s, run_id)
                if report is not None:
                    run = s.get(SyncRun, run_id)
                    reconciliation.record_outcome(s, run, report, approval, self._clock())
                    s.flush()
                # only after a COMPLETE successful pass: failed or partial runs never touch tracking. A full pass
                # updates only what it returned, so a record that was not returned keeps its history.
                seen_by = run_id if mode == MODE_FULL else None
                if status == STATUS_SUCCESS and model == ready_tracking.PICKING:
                    ready_tracking.observe(s, self._clock(), run_id=seen_by)
                    if history is not None:
                        ready_history.apply(s, history, self._clock())
                if status == STATUS_SUCCESS and model == alert_tracking.ALERT:
                    alert_tracking.observe(s, self._clock(), run_id=seen_by)
                    if mode == MODE_FULL:
                        alert_coverage.record(s, run_id)
                self._finish_in(s, run_id, model, status, counts)
                s.commit()
            except Exception:
                s.rollback()
                raise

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
        pass_start = (self._clock() - self._overlap).astimezone(timezone.utc).strftime(ODOO_DATE_FORMAT)
        after_id: int | None = None
        after_wd = wm[0] if incremental else None
        if incremental:
            after_id = wm[1]
        while True:
            if counts["pages_fetched"] >= self._max_pages or counts["records_seen"] >= self._max_records:
                return STATUS_PARTIAL
            page = self._provider.fetch_page(model, fields, after_id=after_id, after_write_date=after_wd,
                                             incremental=incremental, limit=self._page_size)
            counts["pages_fetched"] += 1
            if not incremental:                  # anything but strictly ascending ids makes the pass untrustworthy
                ids = [r["id"] for r in page.records]
                ascending = all(a < b for a, b in zip([after_id or 0] + ids, ids))
                if not ascending or (page.has_more and not ids):
                    self._unclean.add(run_id)
            last_wd = last_id = None
            if page.records:
                last = page.records[-1]
                last_id = last["id"]
                if incremental:
                    last_wd = last.get("write_date")
                    if not isinstance(last_wd, str) or not last_wd:
                        raise ProviderError("bad_response", "A record is missing its modification time.")
                self._store_page(run_id, model, fields, page.records, counts,
                                 (last_wd, last_id) if incremental else None)
                after_id = last_id
                after_wd = last_wd if incremental else None
            if not page.has_more or not page.records:
                break
        if not incremental:  # a completed full pass sets the incremental watermark
            with self._sf() as s:
                self._fence(s, run_id)
                st = s.get(SyncState, (SOURCE_TEST, model)) or SyncState(source_environment=SOURCE_TEST, model=model)
                if catalog.get("write_date") and catalog["write_date"].type == "datetime":
                    st.watermark_write_date, st.watermark_id = pass_start, 0
                s.merge(st)
                s.commit()
        return STATUS_SUCCESS

    def _store_page(self, run_id, model, fields, rows, counts, watermark) -> None:
        now = self._clock()
        ids = [r["id"] for r in rows]
        with self._sf() as s:
            try:
                self._fence(s, run_id)
                existing = set(s.scalars(select(OdooRecord.odoo_id).where(
                    OdooRecord.source_environment == SOURCE_TEST, OdooRecord.model == model,
                    OdooRecord.odoo_id.in_(ids))))
                values = {}
                for r in rows:  # approved fields only; duplicate ids within a page collapse to the last copy
                    wd = r.get("write_date")
                    values[r["id"]] = {
                        "source_environment": SOURCE_TEST, "model": model, "odoo_id": r["id"],
                        "data": {f: r.get(f) for f in fields},
                        "odoo_write_date": wd if isinstance(wd, str) else None,
                        "first_seen_at": now, "last_synced_at": now, "last_run_id": run_id}
                _upsert(s, list(values.values()))
                if watermark:
                    st = s.get(SyncState, (SOURCE_TEST, model)) or SyncState(source_environment=SOURCE_TEST, model=model)
                    st.watermark_write_date, st.watermark_id = watermark
                    s.merge(st)
                s.commit()
            except Exception:
                s.rollback()
                raise
        new = len(set(ids) - existing)
        counts["records_seen"] += len(values)
        counts["records_inserted"] += new
        counts["records_updated"] += len(values) - new
