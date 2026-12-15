"""Which sections each role sees. This only decides what the sidebar shows (convenience): the backend enforces
every permission, so a tampered client still cannot read anything it is not allowed to."""
from __future__ import annotations

from dataclasses import dataclass

from desktop.api import models

KIND_DASHBOARD, KIND_USERS, KIND_DEPARTMENTS, KIND_DEPARTMENT = "dashboard", "users", "departments", "department"


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    kind: str
    department: str | None = None


DASHBOARD = Section("dashboard", "Dashboard", KIND_DASHBOARD)
# Departments that already have a real dashboard page. The backend lets administrators read every department
# (see app.auth.roles.readable_departments), so these are offered to them as well as to management.
ADMIN_DEPARTMENT_PAGES = ("PURCHASE",)


def sections_for(user: models.CurrentUser) -> list[Section]:
    """Fail closed: an unknown role, or a department user without a valid department, gets the dashboard only."""
    if user.role == models.ROLE_ADMINISTRATOR:
        pages = [Section(f"dept:{code}", models.DEPARTMENTS[code], KIND_DEPARTMENT, code) for code in ADMIN_DEPARTMENT_PAGES]
        return [DASHBOARD, *pages, Section("users", "Users", KIND_USERS), Section("departments", "Departments", KIND_DEPARTMENTS)]
    if user.role == models.ROLE_MANAGEMENT:
        return [DASHBOARD] + [Section(f"dept:{code}", name, KIND_DEPARTMENT, code) for code, name in models.DEPARTMENTS.items()]
    if user.role == models.ROLE_DEPARTMENT_USER and user.department in models.DEPARTMENTS:
        return [DASHBOARD, Section(f"dept:{user.department}", models.DEPARTMENTS[user.department], KIND_DEPARTMENT, user.department)]
    return [DASHBOARD]
