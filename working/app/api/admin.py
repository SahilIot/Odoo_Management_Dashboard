# FAST API Admin API Router for managing users and viewing departments.
from __future__ import annotations
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from sqlalchemy.orm import Session
from app.api.deps import deny, get_now, get_session, require_admin
from app.api.schemas import CreateUserRequest, DepartmentOut, UpdateUserRequest, UserOut, user_out
from app.auth import service
from app.auth.service import Conflict, NotFound, PermissionDenied, Principal, ValidationFailed

router = APIRouter(prefix="/admin", tags=["admin"])
_NO_STORE = {"Cache-Control": "no-store"}
_MAX_DB_INT = 2**63 - 1                    # the largest number a PostgreSQL BIGINT can hold

# Error -handling function.
def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, ValidationFailed):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, Conflict):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, NotFound):
        return HTTPException(status_code=404, detail="Not found")
    return HTTPException(status_code=400, detail="Bad request")


@router.get("/users", response_model=list[UserOut])
def list_users(response: Response, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0, le=_MAX_DB_INT),
               actor: Principal = Depends(require_admin), session: Session = Depends(get_session),
               now: datetime = Depends(get_now)) -> list[UserOut]:
    response.headers.update(_NO_STORE)
    return [user_out(u, now) for u in service.list_users(session, actor, limit=limit, offset=offset)]


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(body: CreateUserRequest, response: Response, actor: Principal = Depends(require_admin),
                session: Session = Depends(get_session), now: datetime = Depends(get_now)) -> UserOut:
    response.headers.update(_NO_STORE)
    try:
        user = service.create_user(session, actor, username=body.username, email=body.email,
                                   password=body.password, role=body.role.value,
                                   department=body.department.value if body.department else None, now=now)
    except (ValidationFailed, Conflict) as exc:
        raise _http(exc) from None
    return user_out(user, now)


@router.patch("/users/{user_id}", response_model=UserOut)
def update_user(body: UpdateUserRequest, response: Response, user_id: int = Path(ge=1, le=_MAX_DB_INT),
                actor: Principal = Depends(require_admin), session: Session = Depends(get_session),
                now: datetime = Depends(get_now)) -> UserOut:
    response.headers.update(_NO_STORE)
    changes = body.changes()
    if "role" in changes:
        changes["role"] = changes["role"].value
    if "department" in changes and changes["department"] is not None:
        changes["department"] = changes["department"].value
    try:
        user = service.update_user(session, actor, user_id, now=now, **changes)
    except PermissionDenied as exc:
        raise deny(session, actor, now, exc.reason) from None
    except (ValidationFailed, Conflict, NotFound) as exc:
        raise _http(exc) from None
    return user_out(user, now)


@router.get("/departments", response_model=list[DepartmentOut])
def list_departments(response: Response, actor: Principal = Depends(require_admin),
                     session: Session = Depends(get_session)) -> list[DepartmentOut]:
    response.headers.update(_NO_STORE)
    return [DepartmentOut(code=d.code, name=d.name) for d in service.list_departments(session, actor)]
