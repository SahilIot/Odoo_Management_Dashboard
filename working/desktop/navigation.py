"""Which sections each role sees. This only decides what the sidebar shows (convenience): the backend enforces
every permission, so a tampered client still cannot read anything it is not allowed to.

The application is a focused two-function dashboard: the sidebar holds ONE item, "Dashboard". Its home page shows the two cards
(PO Receipt NEM — Delayed Orders, Incoming QC NEM — Ready Receipts); each card opens its own full-page detail view.
"""
from __future__ import annotations

from dataclasses import dataclass

from desktop.api import models

KIND_DASHBOARD = "dashboard"


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    kind: str
    department: str | None = None


DASHBOARD = Section("dashboard", "Dashboard", KIND_DASHBOARD)


def sections_for(user: models.CurrentUser) -> list[Section]:
    return [DASHBOARD]


def sees_cards(user: models.CurrentUser) -> bool:
    """The cards read Purchase-scoped receipts: Administrator, Management and Purchase department users. Everyone else (and any unknown
    role: fail closed) gets the plain dashboard without cards. The backend gives the same answer, so this is only a convenience."""
    if user.role in (models.ROLE_ADMINISTRATOR, models.ROLE_MANAGEMENT):
        return True
    return user.role == models.ROLE_DEPARTMENT_USER and user.department == "PURCHASE"
