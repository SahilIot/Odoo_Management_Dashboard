# Department-level data access control module.
from __future__ import annotations
from dataclasses import dataclass
from sqlalchemy import Select, false, select
from app.auth.roles import Department, Role, readable_departments
from app.models.sync import SOURCE_TEST, OdooRecord
from app.sync.approved_fields import PROJECT_MODELS, QUALITY_MODELS, RECEIPT_MODELS

# One Odoo model belongs to exactly one department.
MODEL_DEPARTMENT: dict[str, Department] = {
    "purchase.order": Department.PURCHASE,
    "project.task": Department.PROJECT,
    "maintenance.request": Department.MAINTENANCE,
    "quality.alert": Department.QUALITY,
    "helpdesk.ticket": Department.HELPDESK,
}


class DepartmentAccessDenied(Exception):
    def __init__(self, department: Department):
        super().__init__("Department access denied.")
        self.department = department

@dataclass(frozen=True)
class DepartmentScope:
    departments: frozenset[Department]

    @classmethod
    def for_user(cls, role: Role, department: Department | None) -> "DepartmentScope":
        return cls(readable_departments(role, department))

    def allows(self, department: Department) -> bool:
        return department in self.departments

    def require(self, department: Department) -> Department:
        if not self.allows(department):
            raise DepartmentAccessDenied(department)
        return department

    def odoo_models(self) -> list[str]:
        return sorted(model for model, dept in MODEL_DEPARTMENT.items() if dept in self.departments)

def scope_filter(stmt: Select, department_column, scope: DepartmentScope) -> Select:
    codes = sorted(d.value for d in scope.departments)
    return stmt.where(department_column.in_(codes)) if codes else stmt.where(false())

def scoped_odoo_records(scope: DepartmentScope) -> Select:
    models = scope.odoo_models()
    stmt = select(OdooRecord).where(OdooRecord.source_environment == SOURCE_TEST, OdooRecord.removed_at.is_(None))
    return stmt.where(OdooRecord.model.in_(models)) if models else stmt.where(false())

def scoped_receipt_records(scope: DepartmentScope) -> Select:
    stmt = select(OdooRecord).where(OdooRecord.source_environment == SOURCE_TEST, OdooRecord.removed_at.is_(None))
    if not scope.allows(Department.PURCHASE):
        return stmt.where(false())
    return stmt.where(OdooRecord.model.in_(list(RECEIPT_MODELS)))

def scoped_order_records(scope: DepartmentScope) -> Select:
    stmt = select(OdooRecord).where(OdooRecord.source_environment == SOURCE_TEST, OdooRecord.removed_at.is_(None))
    if not scope.allows(Department.PURCHASE):
        return stmt.where(false())
    return stmt.where(OdooRecord.model == "purchase.order")

def scoped_incoming_alert_records(scope: DepartmentScope) -> Select:
    stmt = select(OdooRecord).where(OdooRecord.source_environment == SOURCE_TEST, OdooRecord.removed_at.is_(None))
    if not scope.allows(Department.PURCHASE):
        return stmt.where(false())
    return stmt.where(OdooRecord.model.in_(list(QUALITY_MODELS)))

def scoped_project_records(scope: DepartmentScope) -> Select:
    stmt = select(OdooRecord).where(OdooRecord.source_environment == SOURCE_TEST, OdooRecord.removed_at.is_(None))
    if not scope.allows(Department.PROJECT):
        return stmt.where(false())
    return stmt.where(OdooRecord.model.in_(list(PROJECT_MODELS)))
