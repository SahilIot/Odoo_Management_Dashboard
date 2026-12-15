"""The Purchase access check, shared by the existing Purchase routes and the Purchase Intelligence routes.

Administrator, Management and Purchase department users pass (``DepartmentScope`` allows PURCHASE). Any other
authenticated user gets 403 and an ``access_denied`` audit row; an unauthenticated request gets 401.
"""
from __future__ import annotations

from datetime import datetime

from fastapi import Depends
from sqlalchemy.orm import Session

from app.api.deps import deny, get_now, get_principal, get_session
from app.auth.roles import Department
from app.auth.service import Principal


def require_purchase_access(principal: Principal = Depends(get_principal), session: Session = Depends(get_session),
                            now: datetime = Depends(get_now)) -> Principal:
    if not principal.scope.allows(Department.PURCHASE):
        raise deny(session, principal, now, "department_scope", department=Department.PURCHASE.value)
    return principal
