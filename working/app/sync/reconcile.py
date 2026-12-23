
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.auth import audit
from app.models.sync import (
    RECONCILE_APPLIED,
    RECONCILE_BLOCKED,
    RECONCILE_REPORTED,
    REMOVED_ARCHIVED,
    REMOVED_OUT_OF_SCOPE,
    REMOVED_UNKNOWN,
    SOURCE_TEST,
    OdooRecord,
    SyncRun,
)
from app.sync.approved_fields import RECONCILE_MODELS
from app.sync.provider import ProviderError

LOOKUP_BATCH = 500
WARN_COUNT, WARN_SHARE = 20, 0.10
AUTOMATIC_LABELS = (REMOVED_ARCHIVED, REMOVED_OUT_OF_SCOPE)


@dataclass(frozen=True)
class Approval:
    model: str
    report_id: int
    remove_labelled: bool = False                       # archived and out_of_scope records listed in the report
    unknown_ids: frozenset[int] = field(default_factory=frozenset)


def _live(model: str):
    return (OdooRecord.source_environment == SOURCE_TEST, OdooRecord.model == model, OdooRecord.removed_at.is_(None))


def not_removed(model: str, id_column):
    return ~select(OdooRecord.id).where(OdooRecord.source_environment == SOURCE_TEST, OdooRecord.model == model,
                                        OdooRecord.odoo_id == id_column, OdooRecord.removed_at.is_not(None)).exists()


def candidates(session: Session, model: str, run_id: int) -> list[int]:
    return list(session.scalars(select(OdooRecord.odoo_id).where(
        *_live(model), or_(OdooRecord.last_run_id.is_(None), OdooRecord.last_run_id < run_id)).order_by(OdooRecord.odoo_id)))


def _lookup(provider, model: str, ids: list[int], *, scoped: bool, include_inactive: bool) -> dict[int, dict]:
    found: dict[int, dict] = {}
    for start in range(0, len(ids), LOOKUP_BATCH):
        chunk = ids[start:start + LOOKUP_BATCH]
        wanted = set(chunk)
        for row in provider.lookup(model, chunk, scoped=scoped, include_inactive=include_inactive):
            record_id = row.get("id")
            if type(record_id) is not int or record_id not in wanted or record_id in found:
                raise ProviderError("bad_response", "A lookup returned an unexpected record.")
            found[record_id] = row
    return found


def inspect(session_factory, provider, model: str, run_id: int, records_seen: int, pass_clean: bool, catalog,
            heartbeat) -> dict:
    with session_factory() as session:
        ids = candidates(session, model, run_id)
        live = session.scalar(select(func.count()).select_from(OdooRecord).where(*_live(model))) or 0
    report = {"cached": live, "returned": records_seen, "candidates": len(ids), "items": [], "blocked": None,
              "large": len(ids) > WARN_COUNT and len(ids) > live * WARN_SHARE}

    def blocked(reason: str) -> dict:
        report["blocked"] = reason
        return report

    if not pass_clean:
        return blocked("pagination")
    if records_seen == 0 and live:
        return blocked("zero_records")
    if not ids:
        return report
    active = catalog.get("active")
    if active is not None and active.type != "boolean":
        return blocked("archive_support_unclear")
    has_active = active is not None
    try:
        heartbeat()
        if _lookup(provider, model, ids, scoped=True, include_inactive=False):
            return blocked("candidate_still_in_scope")
        heartbeat()
        found = _lookup(provider, model, ids, scoped=False, include_inactive=has_active)
    except ProviderError as exc:
        return blocked(f"lookup_{exc.code}"[:48])
    for record_id in ids:
        row = found.get(record_id)
        if row is None:
            label = REMOVED_UNKNOWN
        elif has_active and row.get("active") is False:
            label = REMOVED_ARCHIVED
        elif has_active and row.get("active") is not True:
            return blocked("archive_support_unclear")
        else:
            label = REMOVED_OUT_OF_SCOPE
        report["items"].append([record_id, label])
    return report


def latest_report_id(session: Session, model: str, before_run_id: int | None = None) -> int | None:
    stmt = select(func.max(SyncRun.id)).where(SyncRun.source_environment == SOURCE_TEST, SyncRun.model == model,
                                              SyncRun.reconcile_status.is_not(None))
    if before_run_id is not None:
        stmt = stmt.where(SyncRun.id < before_run_id)
    return session.scalar(stmt)


def approved_report(session: Session, approval: Approval, before_run_id: int | None = None) -> dict | None:
    if approval.model not in RECONCILE_MODELS or latest_report_id(session, approval.model, before_run_id) != approval.report_id:
        return None
    run = session.get(SyncRun, approval.report_id)
    if run is None or run.model != approval.model or run.reconcile_status == RECONCILE_BLOCKED:
        return None
    return run.reconcile_report


def describe(session: Session, model: str, report: dict, only: set[int] | None = None) -> list[str]:
    items = [(i, label) for i, label in report["items"] if only is None or i in only]
    rows = {r.odoo_id: r for r in session.scalars(select(OdooRecord).where(
        OdooRecord.source_environment == SOURCE_TEST, OdooRecord.model == model,
        OdooRecord.odoo_id.in_([i for i, _ in items])))} if items else {}
    lines = []
    for record_id, label in items:
        row = rows.get(record_id)
        name = row.data.get("name") if row is not None and isinstance(row.data, dict) else None
        name = "".join(c for c in name if c.isprintable())[:80] if isinstance(name, str) else "(no name)"
        seen = f"{row.last_synced_at:%Y-%m-%d %H:%M} UTC" if row is not None else "never"
        lines.append(f"id {record_id}  {label}  {name}  last returned {seen}")
    return lines


def record_outcome(session: Session, run: SyncRun, report: dict, approval: Approval | None, now: datetime) -> None:
    status, removed, refused = RECONCILE_BLOCKED if report["blocked"] else RECONCILE_REPORTED, [], None
    if approval is not None:
        earlier = approved_report(session, approval, before_run_id=run.id)
        if report["blocked"]:
            refused = "blocked"
        elif earlier is None:
            refused = "report_not_current"
        else:
            approved = {(i, label) for i, label in earlier["items"]}
            removed = [(i, label) for i, label in report["items"] if (i, label) in approved and (
                (label in AUTOMATIC_LABELS and approval.remove_labelled)
                or (label == REMOVED_UNKNOWN and i in approval.unknown_ids))]
            status = RECONCILE_APPLIED
    for record_id, label in removed:
        row = session.scalars(select(OdooRecord).where(*_live(run.model), OdooRecord.odoo_id == record_id)
                              .with_for_update()).one()
        row.removed_at, row.removal_reason = now, label
        audit.record(session, audit.EVENT_RECORD_REMOVED, "success", now=now,
                     detail={"model": run.model, "record_id": record_id, "report_id": approval.report_id,
                             "reason": label})
    run.reconcile_status = status
    run.reconcile_report = {**report, "removed": len(removed), "refused": refused}
