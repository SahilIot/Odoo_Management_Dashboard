"""Authentication tables: departments, users, revoked tokens and the audit log.

Role design: a CHECK-constrained ``role`` column on ``users`` instead of a roles table. There are exactly
three fixed roles, each user has exactly one, and permissions live in code, so a roles table and a join
would add moving parts without adding capability. If roles ever become data-driven (custom roles, many
roles per user), that is a deliberate migration.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, String, UniqueConstraint, true
from sqlalchemy.orm import Mapped, mapped_column

from app.auth.roles import Department, Role
from app.db.base import Base
from app.db.types import BigIntPK, JsonDocument, UtcDateTime

_ROLES_SQL = ", ".join(f"'{r.value}'" for r in Role)
_DEPARTMENTS_SQL = ", ".join(f"'{d.value}'" for d in Department)
OUTCOMES = ("success", "failure", "denied")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class DepartmentRecord(Base):
    __tablename__ = "departments"
    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    __table_args__ = (CheckConstraint(f"code IN ({_DEPARTMENTS_SQL})", name="code_valid"),)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False)
    email: Mapped[str | None] = mapped_column(String(254))
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    department_code: Mapped[str | None] = mapped_column(ForeignKey("departments.code"))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    failed_login_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(UtcDateTime)
    last_login_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    token_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False, default=_utcnow, onupdate=_utcnow)
    __table_args__ = (
        UniqueConstraint("username", name="uq_users_username"),
        UniqueConstraint("email", name="uq_users_email"),
        CheckConstraint("username = lower(username) AND length(username) >= 3", name="username_normalized"),
        CheckConstraint("email IS NULL OR email = lower(email)", name="email_normalized"),
        CheckConstraint(f"role IN ({_ROLES_SQL})", name="role_valid"),
        CheckConstraint(
            "(role = 'department_user' AND department_code IS NOT NULL) OR "
            "(role <> 'department_user' AND department_code IS NULL)", name="department_matches_role"),
        CheckConstraint("failed_login_count >= 0 AND token_version >= 0", name="counters_nonnegative"),
    )


class RevokedToken(Base):
    """Logout / revocation list keyed by the token's ``jti``. Rows can be purged after ``expires_at``."""
    __tablename__ = "revoked_tokens"
    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(BigIntPK, ForeignKey("users.id"), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    revoked_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    __table_args__ = (Index("ix_revoked_tokens_expires_at", "expires_at"),)


class AuditLog(Base):
    """Security events. ``detail`` holds only allow-listed, short, non-secret values (see app.auth.audit)."""
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    occurred_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_user_id: Mapped[int | None] = mapped_column(BigIntPK, ForeignKey("users.id"))
    target_user_id: Mapped[int | None] = mapped_column(BigIntPK, ForeignKey("users.id"))
    detail: Mapped[dict | None] = mapped_column(JsonDocument)
    __table_args__ = (
        CheckConstraint("outcome IN ('success', 'failure', 'denied')", name="outcome_valid"),
        Index("ix_audit_logs_occurred_at", "occurred_at"),
        Index("ix_audit_logs_event_type", "event_type"),
    )
