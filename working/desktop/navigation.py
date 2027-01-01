# Which sections and operation shortcuts are available to different users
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
# the shortcuts to the nine detail pages; the key is the card's key
OPERATIONS = (Section("nem", "Delayed Orders", KIND_OPERATION), Section("backorder", "Backorders", KIND_OPERATION), Section("ready", "Ready Receipts", KIND_OPERATION),
              Section("aging", "Stage Aging", KIND_OPERATION), Section("gr", "GR Pending", KIND_OPERATION),
              Section("dropship", "NEI Dropship", KIND_OPERATION), Section("returns", "Material Returns", KIND_OPERATION),
              Section("rfq", "Overdue RFQs", KIND_OPERATION), Section("jobwork", "JW Out", KIND_OPERATION))

def sections_for(user: models.CurrentUser) -> list[Section]:
    return [DASHBOARD]

def sees_cards(user: models.CurrentUser) -> bool:
    if user.role in (models.ROLE_ADMINISTRATOR, models.ROLE_MANAGEMENT):
        return True
    return user.role == models.ROLE_DEPARTMENT_USER and user.department == "PURCHASE"

def operations_for(user: models.CurrentUser) -> list[Section]:
    return list(OPERATIONS) if sees_cards(user) else []