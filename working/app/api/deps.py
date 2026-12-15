"""Reusable FastAPI dependencies: database session, current principal, role and department checks.

Every protected route depends on ``get_principal`` (valid, unexpired, unrevoked token; account exists and
is active; token version current). Role and department rules are then enforced here on the server, never
by the client. Denials are audited. Responses use fixed, generic text.
"""
from __future__ import annotations

from datetime import datetime
from typing import Callable, Iterator

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.auth import service
from app.auth.roles import Department, Role
from app.auth.scope import DepartmentScope
from app.auth.service import AuthenticationFailed, Principal
from app.core import log as safe_log

_bearer = HTTPBearer(auto_error=False)


def _unavailable() -> HTTPException:
    return HTTPException(status_code=503, detail="Service unavailable")


def unauthenticated() -> HTTPException:
    return HTTPException(status_code=401, detail="Not authenticated", headers={"WWW-Authenticate": "Bearer"})


def forbidden() -> HTTPException:
    return HTTPException(status_code=403, detail="Forbidden")


def get_now(request: Request) -> datetime:
    return request.app.state.clock()


def get_session(request: Request) -> Iterator[Session]:
    try:
        engine = request.app.state.engine_holder.get()
    except Exception as exc:
        safe_log.log_event("db", 40, "database_unavailable", error_type=safe_log.exception_type(exc))
        raise _unavailable() from None
    if engine is None:
        safe_log.log_event("db", 30, "database_not_configured")
        raise _unavailable()
    session = Session(engine, expire_on_commit=False)
    try:
        yield session
    finally:
        session.close()


def get_principal(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
                  session: Session = Depends(get_session), now: datetime = Depends(get_now)) -> Principal:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise unauthenticated()
    try:
        return service.resolve_principal(session, secret=request.app.state.settings.jwt_secret,
                                         token=credentials.credentials, now=now)
    except AuthenticationFailed:
        raise unauthenticated() from None


def deny(session: Session, principal: Principal, now: datetime, reason: str, **detail) -> HTTPException:
    service.record_denied(session, principal, reason, now=now, **detail)
    return forbidden()


def require_roles(*roles: Role) -> Callable[..., Principal]:
    allowed = frozenset(roles)
    required = ",".join(sorted(r.value for r in allowed))

    def dependency(principal: Principal = Depends(get_principal), session: Session = Depends(get_session),
                   now: datetime = Depends(get_now)) -> Principal:
        if principal.role not in allowed:
            raise deny(session, principal, now, "role", required=required)
        return principal

    return dependency


require_admin = require_roles(Role.ADMINISTRATOR)


def get_scope(principal: Principal = Depends(get_principal)) -> DepartmentScope:
    return principal.scope


def require_department_access(department_code: str, principal: Principal = Depends(get_principal),
                              session: Session = Depends(get_session), now: datetime = Depends(get_now)) -> Department:
    """For routes with a ``{department_code}`` path parameter: unknown code -> 404, outside scope -> 403."""
    try:
        department = Department(department_code)
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found") from None
    if not principal.scope.allows(department):
        raise deny(session, principal, now, "department_scope", department=department.value)
    return department
