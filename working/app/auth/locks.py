# DB Concurrency-control module.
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