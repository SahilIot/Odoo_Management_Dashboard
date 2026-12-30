# PO Receipts - Backorders pending for 48 hours or more (NEM and NEI).
# With "Back Order of" filled, the time counts from the creation of the backorder. With it empty, a Ready receipt counts from the moment the source
# system's own status history shows it going from Waiting to Ready. Without such an entry it has no date: it is listed apart and never as delayed.
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta
from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.auth.scope import DepartmentScope, scoped_receipt_records
from app.models.sync import MODE_FULL, SOURCE_TEST, STATUS_SUCCESS, OdooRecord, SyncRun
from app.models.tracking import ORIGIN_SOURCE_HISTORY, READY_STATE, WAITING_STATES, PickingReadyTracking
from app.purchases import rules
from app.purchases.list_cache import ReceiptList, ReceiptListCache, app_cache
from app.purchases.nem_delays import company_of
from app.purchases.receipts import _text
from app.sync import receipt_cache, status
from app.sync.ready_tracking import is_ordinary_po_receipt

LINK = "backorder_id"                      # set by the source system on the receipt it creates for the part not yet received
MIN_AGE = timedelta(hours=48)              # "48 hours or longer": exactly 48 hours is included
CLOSED_STATES = ("done", "cancel")
BY_CREATION, BY_READY, NO_DATE = "created", "ready", "unavailable"       # where the delay is counted from
SEVERITY = "overdue"

@dataclass(frozen=True)
class Backorder:
    id: int
    number: str | None
    company: str
    original: tuple[int, str] | None       # the receipt this one was split from; it can itself be a backorder. None: "Back Order of" is empty
    purchase: tuple[int, str] | None
    supplier: tuple[int, str] | None
    created: datetime | None
    state: str
    basis: str = BY_CREATION
    since: datetime | None = None          # the delay counts from here; None only for NO_DATE

@dataclass(frozen=True)
class BackorderList(ReceiptList):
    synced: bool = True
    undated: tuple = ()                    # Ready receipts without a verified Waiting-to-Ready change

@dataclass(frozen=True)
class BackorderPage:
    items: tuple
    total: int
    truncated: bool
    as_of: datetime | None
    synced: bool
    undated_total: int = 0

def ready_times(session: Session) -> dict[int, datetime]:
    # Receipt -> when it became Ready, only where the source history proves the change from Waiting.
    T = PickingReadyTracking
    rows = session.execute(select(T.picking_id, T.ready_since).where(
        T.source_environment == SOURCE_TEST, T.last_state == READY_STATE, T.ready_origin == ORIGIN_SOURCE_HISTORY, T.ready_from_state.in_(WAITING_STATES)))
    return {picking_id: rules.as_utc(since) for picking_id, since in rows}

def to_ordinary(row, ready: dict[int, datetime]) -> Backorder | None:
    d = row.data if isinstance(row.data, dict) else {}
    company = company_of(rules.relation_pair(d.get("picking_type_id")))
    if not rules.valid_record_id(row.odoo_id) or not is_ordinary_po_receipt(d) or company is None or d.get("state") != READY_STATE:
        return None                                      # not Ready yet: the time has not started
    since = ready.get(row.odoo_id)
    return Backorder(id=row.odoo_id, number=_text(d.get("name")), company=company, original=None, purchase=rules.relation_pair(d.get("purchase_id")),
                     supplier=rules.relation_pair(d.get("partner_id")), created=rules.parse_odoo_datetime(d.get("create_date")), state=READY_STATE,
                     basis=NO_DATE if since is None else BY_READY, since=since)

def to_backorder(row) -> Backorder | None:
    if not rules.valid_record_id(row.odoo_id):
        return None
    d = row.data if isinstance(row.data, dict) else {}
    original, company = rules.relation_pair(d.get(LINK)), company_of(rules.relation_pair(d.get("picking_type_id")))
    state, created = d.get("state"), rules.parse_odoo_datetime(d.get("create_date"))
    if d.get("picking_type_code") != "incoming":
        return None
    if original is None or original[0] == row.odoo_id or company is None or created is None:
        return None
    if not isinstance(state, str) or not state or state in CLOSED_STATES:
        return None
    return Backorder(id=row.odoo_id, number=_text(d.get("name")), company=company, original=original, purchase=rules.relation_pair(d.get("purchase_id")),
                     supplier=rules.relation_pair(d.get("partner_id")), created=created, state=state, since=created)

def age_of(b: Backorder, now: datetime) -> timedelta | None:
    return None if b.since is None else rules.as_utc(now) - b.since

def links_synced(session: Session, scope: DepartmentScope, field: str = LINK) -> bool:
    run = session.scalar(select(func.max(SyncRun.id)).where(SyncRun.source_environment == SOURCE_TEST, SyncRun.model == receipt_cache.PICKING,
                                                            SyncRun.mode == MODE_FULL, SyncRun.status == STATUS_SUCCESS))
    if run is None:
        return False
    rows = scoped_receipt_records(scope).where(OdooRecord.model == receipt_cache.PICKING)
    sample = session.scalar(rows.where(OdooRecord.last_run_id == run).limit(1)) or session.scalar(rows.order_by(OdooRecord.odoo_id).limit(1))
    return sample is None or field in (sample.data or {})

def load(session: Session, scope: DepartmentScope) -> BackorderList:
    # The database drops rows that can never be listed; ``to_backorder`` still decides.
    rows, cut = receipt_cache.stream_rows(session, scope, receipt_cache.PICKING, receipt_cache.MAX_PICKINGS,
                                          where=(OdooRecord.data["state"].as_string().not_in(CLOSED_STATES),
                                                 OdooRecord.data["picking_type_code"].as_string() == "incoming"))
    return build(rows, cut, session, scope)

def build(rows, cut: bool, session: Session, scope: DepartmentScope) -> BackorderList:
    synced = links_synced(session, scope)
    ready = ready_times(session) if synced else {}
    # Before the links were read, a backorder would look like an ordinary receipt, so none of those is shown.
    found = [b for b in (to_backorder(r) or (to_ordinary(r, ready) if synced else None) for r in rows) if b is not None]
    dated = sorted((b for b in found if b.since is not None), key=lambda b: (b.since, b.id))      # longest delay first, then by id
    return BackorderList(tuple(dated), cut, receipt_cache.receipt_as_of(session, scope), synced,
                         tuple(sorted((b for b in found if b.since is None), key=lambda b: b.id)))

def get_backorder_cache(request: Request) -> ReceiptListCache:
    return app_cache(request, "purchase_backorder_cache", load)

def pending(found: ReceiptList, now: datetime, company: str | None = None) -> list[Backorder]:
    return [b for b in found.receipts if age_of(b, now) >= MIN_AGE and company in (None, b.company)]

def undated(found: ReceiptList, company: str | None = None) -> list[Backorder]:
    return [b for b in getattr(found, "undated", ()) if company in (None, b.company)]

def listing(cache: ReceiptListCache, session: Session, scope: DepartmentScope, now: datetime, page: int, page_size: int,
            company: str | None = None, dates: str | None = None) -> BackorderPage:
    found = cache.get(session, scope, now, status.versions(session)[status.RECEIPTS])
    without = undated(found, company)
    eligible = without if dates == NO_DATE else pending(found, now, company)
    start = (page - 1) * page_size
    return BackorderPage(tuple(eligible[start:start + page_size]), len(eligible), found.truncated, found.as_of, getattr(found, "synced", False), len(without))