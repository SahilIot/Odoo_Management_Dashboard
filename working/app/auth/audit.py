"""Audit trail for security events.

Only allow-listed keys with short, plain values may be stored, so a password, token or hash cannot end up
in the log by accident. A violation is a programming error and raises immediately. Failed logins for
unknown usernames store no username at all (people sometimes type a password into the username box).
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.models.auth import OUTCOMES, AuditLog

ALLOWED_DETAIL_KEYS = frozenset({
    "reason", "locked", "old_role", "new_role", "old_department", "new_department", "role", "department",
    "fields", "required", "bootstrap",
})
_FORBIDDEN_PARTS = ("password", "token", "secret", "hash", "authorization", "jwt", "bearer", "credential")
_SAFE_TEXT = re.compile(r"[A-Za-z0-9_.,:\- ]{0,64}")
_SECRET_SHAPES = re.compile(r"bearer|eyj|basic |\$argon2|[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{2,}\.[A-Za-z0-9_-]{2,}", re.IGNORECASE)


def _safe_text(value: Any) -> bool:
    return isinstance(value, str) and bool(_SAFE_TEXT.fullmatch(value)) and not _SECRET_SHAPES.search(value)

EVENT_LOGIN_SUCCESS = "login_success"
EVENT_LOGIN_FAILURE = "login_failure"
EVENT_LOGOUT = "logout"
EVENT_USER_CREATED = "user_created"
EVENT_USER_ACTIVATED = "user_activated"
EVENT_USER_DEACTIVATED = "user_deactivated"
EVENT_ROLE_CHANGED = "role_changed"
EVENT_DEPARTMENT_CHANGED = "department_changed"
EVENT_PASSWORD_RESET = "password_reset"
EVENT_USER_UPDATED = "user_updated"
EVENT_ACCESS_DENIED = "access_denied"


def _clean_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int)):
        return value
    if _safe_text(value):
        return value
    if isinstance(value, (list, tuple)) and len(value) <= 10 and all(_safe_text(v) for v in value):
        return list(value)
    raise ValueError("Unsafe audit detail value.")


def clean_detail(detail: dict[str, Any] | None) -> dict[str, Any] | None:
    if not detail:
        return None
    out: dict[str, Any] = {}
    for key, value in detail.items():
        if key not in ALLOWED_DETAIL_KEYS or any(part in key.lower() for part in _FORBIDDEN_PARTS):
            raise ValueError("Audit detail key is not allowed.")
        out[key] = _clean_value(value)
    return out


def record(session: Session, event_type: str, outcome: str, *, now: datetime, actor_user_id: int | None = None,
           target_user_id: int | None = None, detail: dict[str, Any] | None = None) -> AuditLog:
    """Adds an audit row to the session. The caller commits (together with the change being audited)."""
    if outcome not in OUTCOMES:
        raise ValueError("Unknown audit outcome.")
    row = AuditLog(occurred_at=now, event_type=event_type[:48], outcome=outcome, actor_user_id=actor_user_id,
                   target_user_id=target_user_id, detail=clean_detail(detail))
    session.add(row)
    return row
