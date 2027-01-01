# Job Work Out of NEM and NEI: Ready transfers to subcontractors that have waited 72 hours or more. Read-only, from the synchronised data only.
from __future__ import annotations
from datetime import datetime
from typing import Literal
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session
from app.api.common import (Company, DEFAULT_PAGE_SIZE, MAX_PAGE, MAX_PAGE_SIZE, NO_STORE, LinkInfo, Ref, link_base, link_info, page_count, to_ref)
from app.api.deps import get_now, get_session
from app.api.purchase_access import require_purchase_access
from app.auth.service import Principal
from app.purchases import job_work
from app.purchases.links import build_receipt_url
from app.purchases.list_cache import ReceiptListCache
from app.purchases.receipts import STATE_LABELS, _iso

router = APIRouter(prefix="/transfers", tags=["job-work-out"])
MAX_ID = 2_147_483_647
Check = Literal["ok", "not_synced", "not_confirmed"]

class JobWorkItem(BaseModel):
    id: int
    number: str | None
    company: Literal["NEM", "NEI"]
    original: Ref | None                       # null: "Back Order of" is empty
    source_document: str | None
    vendor: Ref | None
    created: str | None
    basis: Literal["created", "ready", "unavailable"]      # the delay counts from the creation, or from the change from Waiting to Ready
    since: str | None                          # that moment; null, like the delay and the severity, when it is unavailable
    pending_seconds: int | None
    severity: Literal["overdue"] | None
    state: str
    state_label: str
    record_url: str | None

class JobWorkVendor(BaseModel):
    id: int
    name: str
    total: int

class JobWorkFigures(BaseModel):
    nem: int                                   # overdue transfers of each company; together they are the total
    nei: int
    unavailable: int                           # Ready transfers without a date to count from: never part of a total
    oldest_seconds: int | None
    nem_check: Check                           # unless "ok", the count of that company may not be complete
    nei_check: Check

class JobWorkPage(BaseModel):
    title: str
    min_hours: int
    items: list[JobWorkItem]
    total: int
    page: int
    page_size: int
    pages: int
    as_of: str | None
    truncated: bool
    figures: JobWorkFigures                    # of the chosen company
    vendors: list[JobWorkVendor]               # the vendors to choose from: every one with a listed transfer
    link: LinkInfo

def figures_of(f: job_work.Figures) -> JobWorkFigures:
    return JobWorkFigures(nem=f.totals["NEM"], nei=f.totals["NEI"], unavailable=f.undated, oldest_seconds=f.oldest_seconds, nem_check=f.checks["NEM"], nei_check=f.checks["NEI"])

@router.get("/job-work-out", response_model=JobWorkPage)
def job_work_out(request: Request, response: Response, page: int = Query(1, ge=1, le=MAX_PAGE), page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
                 principal: Principal = Depends(require_purchase_access), session: Session = Depends(get_session), now: datetime = Depends(get_now),
                 cache: ReceiptListCache = Depends(job_work.get_job_work_cache), company: Company | None = Query(None),
                 dates: Literal["unavailable"] | None = Query(None), vendor: int | None = Query(None, ge=1, le=MAX_ID)) -> JobWorkPage:
    response.headers.update(NO_STORE)
    found = job_work.listing(cache, session, principal.scope, now, page, page_size, company=company, dates=dates, vendor=vendor)
    base, items = link_base(request), []
    for o in found.items:
        age = job_work.age_of(o, now)
        items.append(JobWorkItem(id=o.id, number=o.number, company=o.company, original=to_ref(o.original), source_document=o.source, vendor=to_ref(o.vendor),
                                 created=_iso(o.created), basis=o.basis, since=_iso(o.since), pending_seconds=None if age is None else int(age.total_seconds()),
                                 severity=None if age is None else job_work.SEVERITY, state=o.state, state_label=STATE_LABELS[o.state], record_url=build_receipt_url(base, o.id)))
    return JobWorkPage(title="JW Out", min_hours=int(job_work.MIN_AGE.total_seconds() // 3600), items=items, total=found.total, page=page, page_size=page_size,
                       pages=page_count(found.total, page_size), as_of=_iso(found.as_of), truncated=found.truncated,
                       figures=figures_of(found.figures),
                       vendors=[JobWorkVendor(id=i, name=n, total=c) for i, n, c in found.vendors], link=link_info(base))
