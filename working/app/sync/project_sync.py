# The syncs for Project Stage Aging: two small complete lists (projects, shared stages), one first read of the pending tasks, then only changes, and an hourly
# look at the known pending tasks by number. Nothing here ever reads all tasks, and Done or Canceled ones are only seen when they change.
from __future__ import annotations
import math
import time
from datetime import timedelta, timezone
from typing import Callable
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core import log as safe_log
from app.models.sync import MODE_INCREMENTAL, SOURCE_TEST, STATUS_SUCCESS, OdooRecord, SyncState
from app.sync import project_status as ps, task_history, task_tracking
from app.sync.approved_fields import PROJECT, TASK, TASK_STAGE
from app.sync.odoo_provider import valid_odoo_datetime, validate_approved_fields
from app.sync.provider import ProviderError
from app.sync.service import KIND, MAX_START_RECORDS, ODOO_DATE_FORMAT, SyncRefused, SyncResult, SyncService, shifted

MAX_LIST_RECORDS = 5_000
Due = Callable[[Session], bool]

class ProjectSync(SyncService):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **{**kwargs, "full_reads": False})
        self._histories = task_history.TaskHistories()
        self._moved = 0
        self._first = False

    def read_list(self, model: str, *, due: Due | None = None) -> SyncResult:
        if model not in (PROJECT, TASK_STAGE):
            raise SyncRefused("This is not one of the small lists.")
        return self._read(model, ps.LIST, lambda m, f, after_id, limit: self._provider.fetch_page(m, f, after_id=after_id, limit=limit), MAX_LIST_RECORDS, due)

    def read_start(self, model: str = TASK, *, due: Due | None = None) -> SyncResult:
        return self._read(TASK, ps.TASK_START, lambda m, f, after_id, limit: self._provider.fetch_pending_tasks(m, f, after_id=after_id, limit=limit), MAX_START_RECORDS, due)

    def read_changes(self, *, due: Due | None = None) -> SyncResult:
        with self._sf() as s:
            if not ps.started(s):
                raise SyncRefused("The pending tasks have not been read yet.")
        self._label = {**self._label, KIND: ps.TASK_CHANGES}
        return self.sync_model(TASK, due=due)

    def check_tasks(self, *, due: Due | None = None) -> SyncResult:
        with self._sf() as s:
            ids = pending_ids(s)
        def known(model, fields, *, after_id, limit):
            part = [i for i in ids if i > after_id][:limit]
            rows = sorted(self._provider.fetch_by_ids(model, fields, part), key=lambda r: r["id"]) if part else []
            return _Part(rows, bool(part) and part[-1] != ids[-1], part[-1] if part else after_id)
        return self._read(TASK, ps.TASK_CHECK, known, len(ids) + 1, due, asked=ids)

    def _read(self, model: str, kind: str, fetch: Callable, most: int, due: Due | None, asked: list[int] | None = None) -> SyncResult:
        t0, label = time.perf_counter(), {KIND: kind}
        run_id = self._start_run(model, MODE_INCREMENTAL, due, label)
        safe_log.log_event("sync", 20, "sync_started", model=model, mode=MODE_INCREMENTAL, run_id=run_id)
        counts = {"pages_fetched": 0, "records_seen": 0, "records_inserted": 0, "records_updated": 0}
        try:
            fields = tuple(self._approved.get(model, ()))
            catalog = self._provider.discover_fields(model)
            validate_approved_fields(model, fields, catalog)
            self._store_catalog(run_id, model, catalog)
            began, fallback = time.monotonic(), (self._clock() - self._overlap).astimezone(timezone.utc).strftime(ODOO_DATE_FORMAT)
            seen, after_id, more, newest = set(), 0, True, ""
            while more:
                if counts["records_seen"] >= most:
                    raise ProviderError("limit", "There are more records than this small read may take.")
                page = fetch(model, fields, after_id=after_id, limit=self._page_size)
                counts["pages_fetched"] += 1
                ids, more = [r["id"] for r in page.records], page.has_more
                if any(a >= b for a, b in zip([after_id] + ids, ids)) or (more and not ids and not isinstance(page, _Part)):
                    raise ProviderError("bad_response", "The records did not arrive in order.")
                newest = max([newest, *(r["write_date"] for r in page.records if valid_odoo_datetime(r.get("write_date")))])
                seen.update(ids)
                after_id = page.reached if isinstance(page, _Part) else ids[-1] if ids else after_id
                if ids:
                    self._store_page(run_id, model, fields, page.records, counts, only_changes=True)
                else:
                    self._heartbeat(run_id)
            if kind == ps.TASK_START:
                label[ps.STARTED] = ps.start_of_tasks()
                with self._sf() as s:
                    state = s.get(SyncState, (SOURCE_TEST, model))
                    known = state is not None and valid_odoo_datetime(state.watermark_write_date)
                if not known:                          # an earlier time stays: what has changed since then is still to be read
                    self._watermarks[run_id] = shifted(newest, -timedelta(seconds=math.ceil(time.monotonic() - began))) if newest else fallback
            else:
                with self._sf() as s:
                    gone = sorted(set(asked if asked is not None else s.scalars(select(OdooRecord.odoo_id).where(OdooRecord.source_environment == SOURCE_TEST,
                                                                                                                 OdooRecord.model == model))) - seen)
                    label |= {ps.MISSING: gone, "missing_changed": int(frozenset(gone) != ps.missing(s, model))}
            self._close_run(run_id, model, MODE_INCREMENTAL, STATUS_SUCCESS, counts, None, None, label=label, covers_model=kind in (ps.TASK_START, ps.LIST))
            return self._finished(run_id, model, MODE_INCREMENTAL, STATUS_SUCCESS, counts, None, t0)
        except Exception as exc:
            return self._stopped(run_id, model, MODE_INCREMENTAL, counts, exc, t0)

    def _close_run(self, run_id, model, mode, status, counts, report, approval, history=None, *, scope=None, label=None, covers_model=None) -> None:
        if model == TASK and status == STATUS_SUCCESS and self._history is not None:
            with self._sf() as s:
                self._first = not ps.compared(s)
                wanted = task_tracking.targets(s, again=(label or {}).get(KIND) == ps.TASK_CHECK, first=self._first)
            if wanted:                                 # network reads, under the lease of this run and before its last transaction
                self._histories = task_history.collect(wanted, self._history, lambda: self._heartbeat(run_id))
        super()._close_run(run_id, model, mode, status, counts, report, approval, history, scope=scope, label=label, covers_model=covers_model)

    def _observe(self, s: Session, run_id: int, model: str, status: str) -> dict:
        if model != TASK or status != STATUS_SUCCESS:
            return {}
        return {ps.MOVED: task_tracking.observe(s, self._clock(), self._histories, first=self._first), **({ps.COMPARED: 1} if self._first else {}), **({"history_error": self._histories.error_code} if self._histories.error_code else {})}

class _Part:                                           # the answer for one group of known numbers; some of them may be gone
    def __init__(self, records: list[dict], has_more: bool, reached: int):
        self.records, self.has_more, self.reached = records, has_more, reached

def pending_ids(session: Session) -> list[int]:
    stmt = select(OdooRecord.odoo_id, OdooRecord.data).where(OdooRecord.source_environment == SOURCE_TEST, OdooRecord.model == TASK,
                                                             OdooRecord.removed_at.is_(None)).order_by(OdooRecord.odoo_id)
    return [i for i, d in session.execute(stmt) if isinstance(d, dict) and task_tracking.is_pending(d)]
