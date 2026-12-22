
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from app.models.sync import SOURCE_TEST, OdooRecord
from app.models.tracking import ORIGIN_OBSERVED_CHANGE, ORIGIN_SOURCE_STATUS_TIME, AlertStageTracking

ALERT = "quality.alert"
BATCH = 1000
RETURN_TOLERANCE = timedelta(minutes=15)   # Odoo's growth may lag the sync clock by this much before a return to the stage is assumed
MAX_NAME = 128


def _insert(session: Session):
    dialect = session.get_bind().dialect.name
    return postgresql.insert if dialect == "postgresql" else sqlite.insert if dialect == "sqlite" else None


def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        raise ValueError("The observation time must be timezone-aware (UTC).")
    return moment.astimezone(timezone.utc)


def read_alert(data: object) -> tuple[int, str, dict, float] | None:
    """(stage id, stage name, status-time object, seconds in the current stage) or None when anything is missing or malformed."""
    if not isinstance(data, dict):
        return None
    stage, status = data.get("stage_id"), data.get("duration_tracking")
    if not (isinstance(stage, (list, tuple)) and len(stage) == 2 and type(stage[0]) is int and stage[0] > 0 and isinstance(stage[1], str)):
        return None
    if not isinstance(status, dict):
        return None
    seconds = status.get(str(stage[0]), 0)             # a stage with no entry yet means "just entered"
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds < 0:
        return None
    return stage[0], stage[1][:MAX_NAME], status, float(seconds)


def observe(session: Session, observed_at: datetime) -> dict:
    """Apply one successful observation. The caller commits (or rolls back) so a failure here changes nothing."""
    now = _utc(observed_at)
    counts = {"tracked": 0, "started": 0, "moved": 0, "returned": 0}
    seen: dict[int, tuple[int, str, dict, float]] = {}
    stmt = (select(OdooRecord.odoo_id, OdooRecord.data).where(OdooRecord.source_environment == SOURCE_TEST, OdooRecord.model == ALERT)
            .order_by(OdooRecord.odoo_id).execution_options(yield_per=2000))
    for odoo_id, data in session.execute(stmt):
        found = read_alert(data)
        if found is not None:
            seen[odoo_id] = found
    ids = sorted(seen)
    insert = _insert(session)
    for start in range(0, len(ids), BATCH):
        chunk = ids[start:start + BATCH]
        rows = {r.alert_id: r for r in session.scalars(
            select(AlertStageTracking).where(AlertStageTracking.source_environment == SOURCE_TEST,
                                             AlertStageTracking.alert_id.in_(chunk)).with_for_update())}
        new = []
        for aid in chunk:
            stage_id, stage_name, status, seconds = seen[aid]
            counts["tracked"] += 1
            row = rows.get(aid)
            if row is None:
                new.append({"source_environment": SOURCE_TEST, "alert_id": aid, "stage_id": stage_id, "stage_name": stage_name,
                            "stage_entry_at": now - timedelta(seconds=seconds), "entry_origin": ORIGIN_SOURCE_STATUS_TIME,
                            "stage_seconds": seconds, "status_json": status, "first_observed_at": now, "last_observed_at": now})
                counts["started"] += 1
                continue
            if now < row.last_observed_at:                     # an older observation arriving late must not rewind anything
                continue
            if row.stage_id != stage_id:
                already = row.status_json.get(str(stage_id), 0) if isinstance(row.status_json, dict) else 0
                stay = max(0.0, seconds - float(already if isinstance(already, (int, float)) and not isinstance(already, bool) else 0))
                row.stage_entry_at, row.entry_origin = now - timedelta(seconds=stay), ORIGIN_OBSERVED_CHANGE
                row.stage_id = stage_id
                counts["moved"] += 1
            elif (seconds - row.stage_seconds) < (now - row.last_observed_at - RETURN_TOLERANCE).total_seconds():
                row.stage_entry_at, row.entry_origin = now, ORIGIN_OBSERVED_CHANGE
                counts["returned"] += 1
            row.stage_name, row.stage_seconds, row.status_json, row.last_observed_at = stage_name, seconds, status, now
        if new:
            if insert is None:
                raise RuntimeError("Unsupported database dialect.")
            session.execute(insert(AlertStageTracking).on_conflict_do_nothing(
                index_elements=["source_environment", "alert_id"]), new)
        session.flush()
    return counts
