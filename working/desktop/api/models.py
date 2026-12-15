"""Typed, validated views of the backend's JSON. Anything unexpected becomes UnexpectedResponse."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from desktop.api.errors import UnexpectedResponse

ROLE_ADMINISTRATOR, ROLE_MANAGEMENT, ROLE_DEPARTMENT_USER = "administrator", "management", "department_user"
ROLE_LABELS = {ROLE_ADMINISTRATOR: "Administrator", ROLE_MANAGEMENT: "Management", ROLE_DEPARTMENT_USER: "Department User"}
# Stable department identifiers (same as the backend) with display names.
DEPARTMENTS: dict[str, str] = {"PURCHASE": "Purchase", "PROJECT": "Project", "MAINTENANCE": "Maintenance",
                               "QUALITY": "Quality", "HELPDESK": "Helpdesk"}


@dataclass(frozen=True)
class CurrentUser:
    id: int
    username: str
    email: str | None
    role: str
    department: str | None
    is_active: bool
    last_login_at: str | None

    @property
    def role_label(self) -> str:
        return ROLE_LABELS.get(self.role, "Unknown role")

    @property
    def department_label(self) -> str:
        return DEPARTMENTS.get(self.department, "None") if self.department else "None"


@dataclass(frozen=True)
class UserRow:
    id: int
    username: str
    email: str | None
    role: str
    department: str | None
    is_active: bool
    locked: bool
    last_login_at: str | None


@dataclass(frozen=True)
class DepartmentRow:
    code: str
    name: str


def _need(data: Mapping[str, Any], key: str, kind: type | tuple, *, optional: bool = False):
    if key not in data:
        raise UnexpectedResponse()
    value = data[key]
    if value is None and optional:
        return None
    if isinstance(value, bool) and kind is not bool and (kind is int or (isinstance(kind, tuple) and int in kind)):
        raise UnexpectedResponse()
    if not isinstance(value, kind):
        raise UnexpectedResponse()
    return value


def _mapping(data: Any) -> Mapping[str, Any]:
    if not isinstance(data, dict):
        raise UnexpectedResponse()
    return data


def parse_current_user(data: Any) -> CurrentUser:
    d = _mapping(data)
    return CurrentUser(_need(d, "id", int), _need(d, "username", str), _need(d, "email", str, optional=True),
                       _need(d, "role", str), _need(d, "department", str, optional=True),
                       _need(d, "is_active", bool), _need(d, "last_login_at", str, optional=True))


def parse_user_row(data: Any) -> UserRow:
    d = _mapping(data)
    return UserRow(_need(d, "id", int), _need(d, "username", str), _need(d, "email", str, optional=True),
                   _need(d, "role", str), _need(d, "department", str, optional=True),
                   _need(d, "is_active", bool), _need(d, "locked", bool), _need(d, "last_login_at", str, optional=True))


def parse_department_row(data: Any) -> DepartmentRow:
    d = _mapping(data)
    return DepartmentRow(_need(d, "code", str), _need(d, "name", str))


def parse_list(data: Any, parser) -> list:
    if not isinstance(data, list) or len(data) > 1000:
        raise UnexpectedResponse()
    return [parser(item) for item in data]
