"""Authentication and user-management logic. All functions take a SQLAlchemy session and an explicit time.

Errors carry fixed, generic text. Nothing here logs, and no password, hash or token is ever put in an
exception, an audit record or a return value other than the one token ``authenticate`` hands back.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import audit, passwords, tokens
from app.auth.locks import lock_administrators
from app.auth.roles import DEPARTMENT_NAMES, Department, Role, role_department_is_consistent
from app.auth.scope import DepartmentScope
from app.core import log as safe_log
from app.models.auth import DepartmentRecord, RevokedToken, User

MAX_FAILED_ATTEMPTS = 5
LOCKOUT_DURATION = timedelta(minutes=15)
USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,63}")
EMAIL_RE = re.compile(r"[^@\s]{1,64}@[^@\s]{1,189}\.[^@\s]{2,}")
UNSET: Any = object()


class AuthenticationFailed(Exception):
    """Generic: wrong credentials, unknown/locked/inactive account, bad or revoked token."""


class PermissionDenied(Exception):
    def __init__(self, reason: str):
        super().__init__("Forbidden")
        self.reason = reason


class ValidationFailed(Exception):
    pass


class Conflict(Exception):
    pass


class NotFound(Exception):
    pass


@dataclass(frozen=True)
class Principal:
    user_id: int
    username: str
    role: Role
    department: Department | None
    token_jti: str
    token_expires_at: datetime

    @property
    def scope(self) -> DepartmentScope:
        return DepartmentScope.for_user(self.role, self.department)


@dataclass(frozen=True)
class LoginResult:
    access_token: str
    expires_in: int
    user: User


# ---- normalisation -----------------------------------------------------------------------------------------------
def normalize_username(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    name = raw.strip().lower()
    return name if USERNAME_RE.fullmatch(name) else None


def normalize_email(raw: object) -> str | None:
    if not isinstance(raw, str):
        raise ValidationFailed("The email address is not valid.")
    email = raw.strip().lower()
    if len(email) > 254 or not EMAIL_RE.fullmatch(email):
        raise ValidationFailed("The email address is not valid.")
    return email


def _department_of(user: User) -> Department | None:
    return Department(user.department_code) if user.department_code else None


def ensure_departments(session: Session) -> None:
    """Idempotently create the five department rows (the migration does the same for a real database)."""
    for dept, name in DEPARTMENT_NAMES.items():
        if session.get(DepartmentRecord, dept.value) is None:
            session.add(DepartmentRecord(code=dept.value, name=name))
    session.commit()


# ---- login / token handling ------------------------------------------------------------------------------------------
def _fail_login(session: Session, now: datetime, reason: str, user: User | None = None, **extra: Any) -> None:
    audit.record(session, audit.EVENT_LOGIN_FAILURE, "failure", now=now,
                 target_user_id=user.id if user else None, detail={"reason": reason, **extra})
    session.commit()
    # Fixed reason code and the account id only; never the username or anything the caller typed.
    safe_log.log_event("auth", 30, "login_failed", reason=reason, user_id=user.id if user else None)
    raise AuthenticationFailed


def authenticate(session: Session, *, username: object, password: object, secret: str, now: datetime,
                 ttl_seconds: int = tokens.DEFAULT_TTL_SECONDS) -> LoginResult:
    name = normalize_username(username)
    user = None
    if name:
        user = session.scalars(select(User).where(User.username == name).with_for_update()).one_or_none()
    pw = password if isinstance(password, str) and len(password) <= passwords.MAX_PASSWORD_LENGTH else ""

    if user is None:
        passwords.verify_dummy(pw)
        _fail_login(session, now, "unknown_user")
    if user.locked_until is not None and user.locked_until > now:
        passwords.verify_dummy(pw)
        _fail_login(session, now, "locked", user)

    if not passwords.verify_password(user.password_hash, pw):
        user.failed_login_count += 1
        locked = user.failed_login_count >= MAX_FAILED_ATTEMPTS
        if locked:
            user.locked_until = now + LOCKOUT_DURATION
            user.failed_login_count = 0
        _fail_login(session, now, "bad_password", user, **({"locked": True} if locked else {}))
    if not user.is_active:
        _fail_login(session, now, "inactive", user)

    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = now
    if passwords.needs_rehash(user.password_hash):
        user.password_hash = passwords.hash_password(pw)
    purge_expired_revocations(session, now)
    audit.record(session, audit.EVENT_LOGIN_SUCCESS, "success", now=now, actor_user_id=user.id)
    token, _claims = tokens.issue_token(secret, user_id=user.id, token_version=user.token_version, now=now,
                                        ttl_seconds=ttl_seconds)
    session.commit()
    safe_log.log_event("auth", 20, "login_success", user_id=user.id)
    return LoginResult(token, ttl_seconds, user)


def purge_expired_revocations(session: Session, now: datetime) -> None:
    session.execute(delete(RevokedToken).where(
        RevokedToken.expires_at < now - timedelta(seconds=tokens.LEEWAY_SECONDS + 1)))


def resolve_principal(session: Session, *, secret: str, token: object, now: datetime) -> Principal:
    try:
        claims = tokens.decode_token(secret, token, now=now)
    except tokens.TokenError:
        raise AuthenticationFailed from None
    if session.get(RevokedToken, claims.jti) is not None:
        raise AuthenticationFailed
    user = session.get(User, claims.user_id)
    if user is None or not user.is_active or user.token_version != claims.token_version:
        raise AuthenticationFailed
    return Principal(user.id, user.username, Role(user.role), _department_of(user), claims.jti, claims.expires_at)


def logout(session: Session, principal: Principal, *, now: datetime) -> None:
    if session.get(RevokedToken, principal.token_jti) is None:
        session.add(RevokedToken(jti=principal.token_jti, user_id=principal.user_id,
                                 expires_at=principal.token_expires_at, revoked_at=now))
    audit.record(session, audit.EVENT_LOGOUT, "success", now=now, actor_user_id=principal.user_id)
    session.commit()
    safe_log.log_event("auth", 20, "logout", user_id=principal.user_id)


def record_denied(session: Session, principal: Principal, reason: str, *, now: datetime, **detail: Any) -> None:
    """Record an access-denied event in its own commit (the request is about to fail with 403)."""
    session.rollback()
    audit.record(session, audit.EVENT_ACCESS_DENIED, "denied", now=now, actor_user_id=principal.user_id,
                 detail={"reason": reason, **detail})
    session.commit()
    safe_log.log_event("auth", 30, "access_denied", reason=reason, user_id=principal.user_id,
                       role=principal.role.value)


# ---- user management (administrators only) --------------------------------------------------------------------------------
def _require_admin(actor: Principal) -> None:
    if actor.role is not Role.ADMINISTRATOR:
        raise PermissionDenied("not_administrator")


def _parse_role(value: object) -> Role:
    try:
        return Role(value)
    except ValueError:
        raise ValidationFailed("The role is not valid.") from None


def _parse_department(value: object, session: Session) -> Department | None:
    if value is None:
        return None
    try:
        dept = Department(value)
    except ValueError:
        raise ValidationFailed("The department is not valid.") from None
    if session.get(DepartmentRecord, dept.value) is None:
        raise ValidationFailed("The department is not valid.")
    return dept


def _validated_password(password: object, username: str) -> str:
    try:
        return passwords.hash_password(passwords.validate_password_policy(password, username))
    except passwords.PasswordPolicyError as exc:
        raise ValidationFailed(str(exc)) from None


def create_user(session: Session, actor: Principal | None, *, username: object, email: object, password: object,
                role: object, department: object, now: datetime, bootstrap: bool = False) -> User:
    if actor is not None:
        _require_admin(actor)
    elif not bootstrap:
        raise PermissionDenied("not_administrator")
    name = normalize_username(username)
    if name is None:
        raise ValidationFailed("The username must be 3-64 characters: letters, digits, '.', '_' or '-'.")
    mail = normalize_email(email) if email is not None else None
    parsed_role = _parse_role(role)
    parsed_dept = _parse_department(department, session)
    if not role_department_is_consistent(parsed_role, parsed_dept):
        raise ValidationFailed("A department user needs exactly one department; other roles must have none.")
    if parsed_role is Role.ADMINISTRATOR:
        lock_administrators(session)          # re-entrant in the same transaction (bootstrap already holds it)
    user = User(username=name, email=mail, password_hash=_validated_password(password, name),
                role=parsed_role.value, department_code=parsed_dept.value if parsed_dept else None,
                is_active=True, failed_login_count=0, token_version=0, created_at=now, updated_at=now)
    session.add(user)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise Conflict("The username or email address is already in use.") from None
    detail: dict[str, Any] = {"role": parsed_role.value}
    if parsed_dept:
        detail["department"] = parsed_dept.value
    if bootstrap:
        detail["bootstrap"] = True
    audit.record(session, audit.EVENT_USER_CREATED, "success", now=now,
                 actor_user_id=actor.user_id if actor else None, target_user_id=user.id, detail=detail)
    session.commit()
    return user


def update_user(session: Session, actor: Principal, user_id: int, *, now: datetime, email: Any = UNSET,
                role: Any = UNSET, department: Any = UNSET, is_active: Any = UNSET, password: Any = UNSET) -> User:
    _require_admin(actor)
    if role is not UNSET or is_active is not UNSET:
        # Same lock as the bootstrap, taken BEFORE any row lock (fixed order: advisory lock, then row) and held
        # until this transaction commits, so the "last active administrator" check and the write are one step.
        lock_administrators(session)
    user = session.scalars(select(User).where(User.id == user_id).with_for_update()).one_or_none()
    if user is None:
        raise NotFound("User not found.")
    privileged = [n for n, v in (("role", role), ("department", department), ("is_active", is_active),
                                 ("password", password)) if v is not UNSET]
    if user.id == actor.user_id and privileged:
        raise PermissionDenied("self_modification")

    old_role, old_dept, old_active = Role(user.role), _department_of(user), user.is_active
    new_role = _parse_role(role) if role is not UNSET else old_role
    if department is not UNSET:
        new_dept = _parse_department(department, session)
    elif new_role is not old_role and new_role is not Role.DEPARTMENT_USER:
        new_dept = None                      # leaving the department-user role clears the department
    else:
        new_dept = old_dept
    if not role_department_is_consistent(new_role, new_dept):
        raise ValidationFailed("A department user needs exactly one department; other roles must have none.")
    if is_active is not UNSET and not isinstance(is_active, bool):
        raise ValidationFailed("is_active must be true or false.")
    new_active = old_active if is_active is UNSET else is_active
    if (old_role is Role.ADMINISTRATOR and old_active
            and (new_role is not Role.ADMINISTRATOR or not new_active)
            and active_administrator_count(session, excluding_user_id=user.id) < 1):
        raise Conflict("At least one active administrator must remain.")
    new_hash = _validated_password(password, user.username) if password is not UNSET else None
    new_email = (normalize_email(email) if email is not None else None) if email is not UNSET else user.email

    changes: list[tuple[str, dict[str, Any]]] = []
    invalidate = False
    if new_role is not old_role:
        changes.append((audit.EVENT_ROLE_CHANGED, {"old_role": old_role.value, "new_role": new_role.value}))
        invalidate = True
    if new_dept != old_dept:
        changes.append((audit.EVENT_DEPARTMENT_CHANGED, {"old_department": old_dept.value if old_dept else None,
                                                         "new_department": new_dept.value if new_dept else None}))
        invalidate = True
    if is_active is not UNSET and is_active != old_active:
        changes.append((audit.EVENT_USER_ACTIVATED if is_active else audit.EVENT_USER_DEACTIVATED, {}))
        invalidate = True
        if is_active:
            user.failed_login_count, user.locked_until = 0, None
    if new_hash is not None:
        changes.append((audit.EVENT_PASSWORD_RESET, {}))
        user.password_hash = new_hash
        user.failed_login_count, user.locked_until = 0, None
        invalidate = True
    if new_email != user.email:
        changes.append((audit.EVENT_USER_UPDATED, {"fields": ["email"]}))
        user.email = new_email
    if not changes:
        return user

    user.role, user.department_code = new_role.value, new_dept.value if new_dept else None
    if is_active is not UNSET:
        user.is_active = is_active
    if invalidate:
        user.token_version += 1
    user.updated_at = now
    for event, detail in changes:
        audit.record(session, event, "success", now=now, actor_user_id=actor.user_id, target_user_id=user.id,
                     detail=detail or None)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise Conflict("The username or email address is already in use.") from None
    return user


def list_users(session: Session, actor: Principal, *, limit: int, offset: int) -> list[User]:
    _require_admin(actor)
    return list(session.scalars(select(User).order_by(User.id).limit(limit).offset(offset)))


def list_departments(session: Session, actor: Principal) -> list[DepartmentRecord]:
    _require_admin(actor)
    return list(session.scalars(select(DepartmentRecord).order_by(DepartmentRecord.code)))


def active_administrator_count(session: Session, *, excluding_user_id: int | None = None) -> int:
    stmt = select(func.count()).select_from(User).where(User.role == Role.ADMINISTRATOR.value, User.is_active.is_(True))
    if excluding_user_id is not None:
        stmt = stmt.where(User.id != excluding_user_id)
    return session.scalar(stmt) or 0


def administrator_count(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(User).where(User.role == Role.ADMINISTRATOR.value)) or 0
