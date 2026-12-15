"""Roles and departments (stable internal identifiers, never display names)."""
from __future__ import annotations

from enum import Enum


class Role(str, Enum):
    ADMINISTRATOR = "administrator"
    MANAGEMENT = "management"
    DEPARTMENT_USER = "department_user"


class Department(str, Enum):
    PURCHASE = "PURCHASE"
    PROJECT = "PROJECT"
    MAINTENANCE = "MAINTENANCE"
    QUALITY = "QUALITY"
    HELPDESK = "HELPDESK"


DEPARTMENT_NAMES: dict[Department, str] = {
    Department.PURCHASE: "Purchase",
    Department.PROJECT: "Project",
    Department.MAINTENANCE: "Maintenance",
    Department.QUALITY: "Quality",
    Department.HELPDESK: "Helpdesk",
}
ALL_DEPARTMENTS: frozenset[Department] = frozenset(Department)


def readable_departments(role: Role, department: Department | None) -> frozenset[Department]:
    """Which departments' data a user may READ. Fail closed: anything unexpected yields an empty set.

    All business data is read-only in this application, so management's "read-only" status needs no
    separate write rule: there is no write path for business data.
    """
    if role in (Role.ADMINISTRATOR, Role.MANAGEMENT):
        return ALL_DEPARTMENTS
    if role is Role.DEPARTMENT_USER and department is not None:
        return frozenset({department})
    return frozenset()


def role_department_is_consistent(role: Role, department: Department | None) -> bool:
    """A department user needs exactly one department; administrators and management have none."""
    if role is Role.DEPARTMENT_USER:
        return department is not None
    return department is None
