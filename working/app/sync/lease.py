
from __future__ import annotations
from datetime import UTC, datetime, timedelta
from sqlalchemy import select, text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from app.models.sync import SOURCE_TEST, SyncLease

LEASE_TTL = timedelta(minutes=10)


class LeaseLost(Exception):
    """Another worker owns this model now. Nothing more may be written."""


def db_now(session: Session) -> datetime:
    if session.get_bind().dialect.name == "postgresql":
        return session.execute(text("SELECT clock_timestamp()")).scalar_one().astimezone(UTC)
    value = session.execute(text("SELECT strftime('%Y-%m-%d %H:%M:%f', 'now')")).scalar_one()      # isolated tests only
    return datetime.fromisoformat(value).replace(tzinfo=UTC)


def locked_lease(session: Session, model: str) -> SyncLease:
    insert = postgresql.insert if session.get_bind().dialect.name == "postgresql" else sqlite.insert
    session.execute(insert(SyncLease).values(source_environment=SOURCE_TEST, model=model, token=0)
                    .on_conflict_do_nothing(index_elements=["source_environment", "model"]))
    return session.scalars(select(SyncLease).where(SyncLease.source_environment == SOURCE_TEST, SyncLease.model == model)
                           .with_for_update().execution_options(populate_existing=True)).one()


def is_free(session: Session, lease: SyncLease) -> bool:
    return lease.run_id is None or lease.expires_at is None or lease.expires_at <= db_now(session)


def take(session: Session, lease: SyncLease, run_id: int, ttl: timedelta = LEASE_TTL) -> int:
    lease.token += 1
    lease.run_id, lease.expires_at = run_id, db_now(session) + ttl
    session.flush()
    return lease.token


def hold(session: Session, model: str, token: int, ttl: timedelta = LEASE_TTL) -> SyncLease:
    lease = locked_lease(session, model)
    if lease.token != token or lease.run_id is None:
        raise LeaseLost
    lease.expires_at = db_now(session) + ttl
    session.flush()
    return lease


def release(lease: SyncLease) -> None:
    lease.run_id = lease.expires_at = None
