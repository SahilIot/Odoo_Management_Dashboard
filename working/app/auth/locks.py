"""The one advisory lock that serialises every operation able to change who the administrators are.

PostgreSQL ``pg_advisory_xact_lock`` is a transaction-level lock: it is taken inside the current
transaction and released automatically at COMMIT or ROLLBACK, so it cannot leak. Both the first-administrator
bootstrap and every administrator role / active-status change take THIS lock (same key, same function)
before they count administrators, and keep it until their own commit. The count and the write therefore
happen in one critical section.

Other databases (the SQLite used by the unit tests) have no such lock and the function does nothing there.
It returns whether a lock was taken. Concurrency behaviour is therefore only provable against PostgreSQL.
The lock relies on PostgreSQL's default READ COMMITTED isolation (each statement sees the latest committed
rows once the lock is held); the engine in app/db/session.py does not change the isolation level.
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

# Arbitrary fixed 64-bit constant, specific to this application ("admin roster").
ADMIN_ROSTER_LOCK_KEY = 7_410_200_001


def lock_administrators(session: Session) -> bool:
    if session.get_bind().dialect.name != "postgresql":
        return False
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": ADMIN_ROSTER_LOCK_KEY})
    return True
