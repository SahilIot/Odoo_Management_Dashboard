# Ready state tracking engine for Odoo stock pickings
from __future__ import annotations
from datetime import datetime, timezone
from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session
from app.models.sync import SOURCE_TEST, OdooRecord
from app.models.tracking import ORIGIN_BASELINE, ORIGIN_TRANSITION, READY_STATE, WAITING_STATES, PickingReadyTracking
from app.sync.approved_fields import CLOSED_STATES, JOB_WORK_CODE, JOB_WORK_COMPANIES, PO_RECEIPT_TYPES, TRACKED_OPERATION_COMPANIES

PICKING = "stock.picking"
BATCH = 1000
MAX_STATE = 16

def _type_name(picking_type) -> str | None:
    if not (isinstance(picking_type, (list, tuple)) and len(picking_type) == 2 and isinstance(picking_type[1], str)):
        return None
    return picking_type[1].rsplit(": ", 1)[-1].strip()

def is_tracked_type(picking_type) -> bool:
    return _type_name(picking_type) in TRACKED_OPERATION_COMPANIES

def is_ordinary_po_receipt(data: dict) -> bool:
    # A PO receipt whose "Back Order of" is empty. The sync stores an empty link as null and refuses unreadable ones; anything else is not taken for empty.
    return data.get("picking_type_code") == "incoming" and data.get("backorder_id") in (None, False) and _type_name(data.get("picking_type_id")) in PO_RECEIPT_TYPES

def job_work_company(data: dict) -> str | None:
    # Only the full name counts, with its warehouse: each company has a type of its own, so the name says the company as well.
    pair = data.get("picking_type_id")
    if data.get("picking_type_code") != JOB_WORK_CODE or not isinstance(pair, (list, tuple)) or len(pair) != 2 or not isinstance(pair[1], str):
        return None
    return JOB_WORK_COMPANIES.get(pair[1])

def is_ordinary_job_work(data: dict) -> bool:            # with "Back Order of" filled its time counts from the creation, so no history is needed
    return data.get("backorder_id") in (None, False) and job_work_company(data) is not None

def is_tracked(data) -> bool:
    return isinstance(data, dict) and (is_tracked_type(data.get("picking_type_id")) or is_ordinary_po_receipt(data) or is_ordinary_job_work(data))

def _insert(session: Session):
    dialect = session.get_bind().dialect.name
    return postgresql.insert if dialect == "postgresql" else sqlite.insert if dialect == "sqlite" else None

def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        raise ValueError("The observation time must be timezone-aware (UTC).")
    return moment.astimezone(timezone.utc)

def observe(session: Session, observed_at: datetime, run_id: int | None = None) -> dict:
    now = _utc(observed_at)
    counts = {"tracked": 0, "started": 0, "baselined": 0, "cleared": 0}
    seen: dict[int, tuple[str, str]] = {}
    stmt = (select(OdooRecord.odoo_id, OdooRecord.data).where(OdooRecord.source_environment == SOURCE_TEST, OdooRecord.model == PICKING,
                                                    OdooRecord.removed_at.is_(None))
            .order_by(OdooRecord.odoo_id).execution_options(yield_per=2000))
    if run_id is not None:
        stmt = stmt.where(OdooRecord.last_run_id == run_id)
    for odoo_id, data in session.execute(stmt):
        if not is_tracked(data):
            continue
        state = data.get("state")
        if not isinstance(state, str) or not state or len(state) > MAX_STATE:
            continue                                          # unknown state: leave any existing row untouched
        seen[odoo_id] = (state, data["picking_type_id"][1][:128])
    ids = sorted(seen)
    insert = _insert(session)
    for start in range(0, len(ids), BATCH):
        chunk = ids[start:start + BATCH]
        rows = {r.picking_id: r for r in session.scalars(
            select(PickingReadyTracking).where(PickingReadyTracking.source_environment == SOURCE_TEST,
                                               PickingReadyTracking.picking_id.in_(chunk)).with_for_update())}
        new = []
        for pid in chunk:
            state, type_name = seen[pid]
            counts["tracked"] += 1
            row = rows.get(pid)
            ready = state == READY_STATE
            if row is None:
                if state in CLOSED_STATES and (_type_name([pid, type_name]) in PO_RECEIPT_TYPES or type_name in JOB_WORK_COMPANIES):
                    continue                                      # a finished PO receipt or job work transfer is never listed: no row for the thousands of old ones
                new.append({"source_environment": SOURCE_TEST, "picking_id": pid, "operation_type": type_name, "last_state": state,
                            "ready_since": now if ready else None, "ready_origin": ORIGIN_BASELINE if ready else None,
                            "first_observed_at": now, "last_observed_at": now,
                            "waiting_since": now if state in WAITING_STATES else None, "ready_from_state": None})
                counts["baselined"] += ready
                continue
            if ready and row.last_state != READY_STATE:
                row.ready_since, row.ready_origin, row.ready_from_state = now, ORIGIN_TRANSITION, row.last_state
                row.history_message_id = row.history_checked_message_id = None
                if row.last_state not in WAITING_STATES:
                    row.waiting_since = None
                counts["started"] += 1
            elif not ready:
                if row.ready_since is not None:
                    row.ready_since, row.ready_origin, row.ready_from_state = None, None, None
                    row.history_message_id = row.history_checked_message_id = None
                    counts["cleared"] += 1
                if state not in WAITING_STATES:
                    row.waiting_since = None
                elif row.last_state not in WAITING_STATES:
                    row.waiting_since = now                   # newly seen Waiting; the two waiting states are one spell
            row.last_state, row.operation_type = state, type_name
            if row.last_observed_at is None or now > row.last_observed_at:
                row.last_observed_at = now
        if new:
            if insert is None:
                raise RuntimeError("Unsupported database dialect.")
            session.execute(insert(PickingReadyTracking).on_conflict_do_nothing(
                index_elements=["source_environment", "picking_id"]), new)
        session.flush()
    return counts
