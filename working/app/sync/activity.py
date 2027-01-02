# Which desktop applications are open right now. Kept in PostgreSQL, so every backend worker sees the same sessions.
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session
from app.models.auth import ActiveSession, User
from app.sync.lease import db_now

KEEP = timedelta(days=1)                   # rows of applications that never said goodbye are removed after this

@dataclass(frozen=True)
class Activity:
    count: int
    oldest_started_at: datetime | None     # since when somebody has been here without a break of one session
    refresh_requested_at: datetime | None

NOBODY = Activity(0, None, None)

def heartbeat(session: Session, jti: str, user_id: int) -> None:
    now = db_now(session)
    insert = postgresql.insert if session.get_bind().dialect.name == "postgresql" else sqlite.insert
    stmt = insert(ActiveSession).values(jti=jti, user_id=user_id, started_at=now, last_heartbeat_at=now)
    session.execute(stmt.on_conflict_do_update(index_elements=["jti"], set_={"last_heartbeat_at": now}))
    session.commit()                       # before the clean-up, so two returning applications never wait for each other's row
    session.execute(delete(ActiveSession).where(ActiveSession.last_heartbeat_at < now - KEEP))
    session.commit()

def request_refresh(session: Session, jti: str) -> None:
    session.execute(update(ActiveSession).where(ActiveSession.jti == jti).values(refresh_requested_at=db_now(session)))
    session.commit()

def end(session: Session, jti: str) -> None:
    session.execute(delete(ActiveSession).where(ActiveSession.jti == jti))
    session.commit()

def current(session: Session, idle_timeout: timedelta) -> Activity:
    A = ActiveSession
    row = session.execute(select(func.count(), func.min(A.started_at), func.max(A.refresh_requested_at)).select_from(A)
                          .where(A.last_heartbeat_at > db_now(session) - idle_timeout)).one()
    return Activity(int(row[0] or 0), row[1], row[2])

def current_of(session: Session, idle_timeout: timedelta, roles: tuple[str, ...]) -> Activity:
    # The same, but only the applications of users with one of these roles. Another user neither counts nor asks for a refresh here.
    A = ActiveSession
    row = session.execute(select(func.count(), func.min(A.started_at), func.max(A.refresh_requested_at)).select_from(A).join(User, User.id == A.user_id)
                          .where(A.last_heartbeat_at > db_now(session) - idle_timeout, User.role.in_(roles), User.is_active)).one()
    return Activity(int(row[0] or 0), row[1], row[2])
