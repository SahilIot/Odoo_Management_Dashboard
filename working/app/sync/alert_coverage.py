# Which companies the quality alert syncs have covered, kept with each run.
from __future__ import annotations
from dataclasses import dataclass
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.models.sync import SOURCE_TEST, STATUS_RUNNING, STATUS_SUCCESS, SyncRun
from app.sync.alert_tracking import ALERT
from app.sync.approved_fields import QUALITY_COMPANIES, QUALITY_MODELS

COMPANIES = tuple(QUALITY_COMPANIES.values())        # what the fixed quality.alert filter asks the source system for
KEY = "companies"                                    # stored beside the reconciliation details of the run
# Runs from before the companies were recorded: every one of them covered NEM; whether NEI was included is not known.
UNRECORDED_COMPANIES = ("NEM",)
YES, NO, UNKNOWN = "yes", "no", "unknown"


@dataclass(frozen=True)
class CompanySync:
    company: str
    synced: str                                      # has a successful sync ever covered this company: yes, no or unknown
    last_failed: bool                                # the latest attempt failed or did not complete


def record(session: Session, run_id: int) -> None:
    run = session.get(SyncRun, run_id)
    run.reconcile_report = {**(run.reconcile_report or {}), KEY: list(COMPANIES)}


def statuses(session: Session) -> tuple[CompanySync, ...]:
    runs = session.execute(select(SyncRun.model, SyncRun.status, SyncRun.reconcile_report[KEY]).where(
        SyncRun.source_environment == SOURCE_TEST, SyncRun.model.in_(QUALITY_MODELS), SyncRun.status != STATUS_RUNNING)
        .order_by(SyncRun.id)).all()
    covered, unrecorded, last_failed = set(), False, False
    for model, status, companies in runs:
        if status != STATUS_SUCCESS:
            last_failed = True                       # a failed stage list also stops the alerts from being read
        elif model == ALERT:
            last_failed = False
            if isinstance(companies, list):
                covered.update(c for c in companies if isinstance(c, str))
            else:
                unrecorded = True
    if unrecorded:
        covered.update(UNRECORDED_COMPANIES)
    return tuple(CompanySync(c, YES if c in covered else UNKNOWN if unrecorded else NO, last_failed) for c in COMPANIES)
