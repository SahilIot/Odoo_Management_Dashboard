"""Which sections each role sees. This only decides what the sidebar shows (convenience): the backend enforces
every permission, so a tampered client still cannot read anything it is not allowed to.

The sidebar holds "Dashboard" (the home page with the four cards) and, for everyone who sees the cards, one shortcut per card to its
full-page detail view. There is nothing else to navigate to.
"""
from __future__ import annotations

from dataclasses import dataclass

from desktop.api import models

KIND_DASHBOARD, KIND_OPERATION = "dashboard", "operation"


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    kind: str
    department: str | None = None


DASHBOARD = Section("dashboard", "Dashboard", KIND_DASHBOARD)
# the shortcuts to the four detail pages; the key is the card's key
OPERATIONS = (Section("nem", "Delayed Orders", KIND_OPERATION), Section("ready", "Ready Receipts", KIND_OPERATION),
              Section("aging", "Stage Aging", KIND_OPERATION), Section("gr", "GR Pending", KIND_OPERATION))


def sections_for(user: models.CurrentUser) -> list[Section]:
    return [DASHBOARD]


def sees_cards(user: models.CurrentUser) -> bool:
    """The cards read Purchase-scoped receipts: Administrator, Management and Purchase department users. Everyone else (and any unknown
    role: fail closed) gets the plain dashboard without cards. The backend gives the same answer, so this is only a convenience."""
    if user.role in (models.ROLE_ADMINISTRATOR, models.ROLE_MANAGEMENT):
        return True
    return user.role == models.ROLE_DEPARTMENT_USER and user.department == "PURCHASE"


def operations_for(user: models.CurrentUser) -> list[Section]:
    return list(OPERATIONS) if sees_cards(user) else []
