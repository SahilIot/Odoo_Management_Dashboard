"""Dashboard-side Ready tracking of the tracked receipt type ("Incoming QC NEM"). Writes ONLY to the dashboard's own database.

``observe`` is called by the synchroniser after a COMPLETELY successful stock.picking synchronisation (never after a failed or partial
one), with the time of that successful observation. It reads the cached picking rows (nothing contacts Odoo) and applies the rules:

* first seen already Ready            -> ready_since = now, origin "baseline" (the true Ready time is unknown)
* seen in another state, then Ready   -> ready_since = now, origin "observed_transition"
* still Ready                         -> ready_since is kept; it is never reset by a later sync
* no longer Ready                     -> ready_since and origin are cleared; a later return to Ready starts a new period
* a row whose state is missing or unreadable is left exactly as it was

All times are UTC. A row is unique per (source environment, picking id): inserts use ON CONFLICT DO NOTHING and the rows being changed are
locked, so a second writer cannot create a duplicate or reset a timestamp.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from app.models.sync import SOURCE_TEST, OdooRecord
from app.models.tracking import ORIGIN_BASELINE, ORIGIN_TRANSITION, READY_STATE, PickingReadyTracking
from app.sync.approved_fields import TRACKED_OPERATION_TYPE

PICKING = "stock.picking"
BATCH = 1000
MAX_STATE = 16


def is_tracked_type(picking_type) -> bool:
    """Odoo shows an operation type as "Warehouse: Name"; the NAME after the last ': ' must be exactly the tracked one."""
    if not (isinstance(picking_type, (list, tuple)) and len(picking_type) == 2 and isinstance(picking_type[1], str)):
        return False
    return picking_type[1].rsplit(": ", 1)[-1].strip() == TRACKED_OPERATION_TYPE


def _insert(session: Session):
    dialect = session.get_bind().dialect.name
    return postgresql.insert if dialect == "postgresql" else sqlite.insert if dialect == "sqlite" else None


def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        raise ValueError("The observation time must be timezone-aware (UTC).")
    return moment.astimezone(timezone.utc)


def observe(session: Session, observed_at: datetime) -> dict:
    """Apply one successful observation. The caller commits (or rolls back) so a failure here changes nothing."""
    now = _utc(observed_at)
    counts = {"tracked": 0, "started": 0, "baselined": 0, "cleared": 0}
    seen: dict[int, tuple[str, str]] = {}
    stmt = (select(OdooRecord.odoo_id, OdooRecord.data).where(OdooRecord.source_environment == SOURCE_TEST, OdooRecord.model == PICKING)
            .order_by(OdooRecord.odoo_id).execution_options(yield_per=2000))
    for odoo_id, data in session.execute(stmt):
        if not isinstance(data, dict) or not is_tracked_type(data.get("picking_type_id")):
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
                new.append({"source_environment": SOURCE_TEST, "picking_id": pid, "operation_type": type_name, "last_state": state,
                            "ready_since": now if ready else None, "ready_origin": ORIGIN_BASELINE if ready else None,
                            "first_observed_at": now, "last_observed_at": now})
                counts["baselined"] += ready
                continue
            if ready and row.last_state != READY_STATE:
                row.ready_since, row.ready_origin = now, ORIGIN_TRANSITION
                counts["started"] += 1
            elif not ready and row.ready_since is not None:
                row.ready_since, row.ready_origin = None, None
                counts["cleared"] += 1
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
