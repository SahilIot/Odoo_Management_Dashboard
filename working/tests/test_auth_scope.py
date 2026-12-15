"""Department scope rules and the structural guarantee that Odoo records cannot be read unscoped."""
import re
from pathlib import Path

import pytest
from sqlalchemy import Column, Integer, String, select, table, column
from sqlalchemy.orm import Session

from app.auth.roles import ALL_DEPARTMENTS, Department, Role, readable_departments, role_department_is_consistent
from app.auth.scope import MODEL_DEPARTMENT, DepartmentAccessDenied, DepartmentScope, scope_filter, scoped_odoo_records
from tests.auth_support import Clock, fast_hasher, make_engine, seed_users  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.usefixtures("fast_hasher")


def test_exactly_five_departments_with_stable_identifiers():
    assert [d.value for d in Department] == ["PURCHASE", "PROJECT", "MAINTENANCE", "QUALITY", "HELPDESK"]
    assert set(MODEL_DEPARTMENT.values()) == set(Department) and len(MODEL_DEPARTMENT) == 5


@pytest.mark.parametrize("role", [Role.ADMINISTRATOR, Role.MANAGEMENT])
def test_administrators_and_management_read_everything(role):
    scope = DepartmentScope.for_user(role, None)
    assert scope.departments == frozenset(Department) == frozenset(ALL_DEPARTMENTS) and len(scope.odoo_models()) == 5


@pytest.mark.parametrize("dept", list(Department))
def test_department_users_read_only_their_own(dept):
    scope = DepartmentScope.for_user(Role.DEPARTMENT_USER, dept)
    assert scope.departments == {dept} and scope.allows(dept) and scope.require(dept) == dept
    for other in set(Department) - {dept}:
        assert not scope.allows(other)
        with pytest.raises(DepartmentAccessDenied):
            scope.require(other)
    assert scope.odoo_models() == [m for m, d in MODEL_DEPARTMENT.items() if d == dept]


def test_scope_fails_closed():
    assert readable_departments(Role.DEPARTMENT_USER, None) == frozenset()
    scope = DepartmentScope.for_user(Role.DEPARTMENT_USER, None)
    assert scope.odoo_models() == [] and not any(scope.allows(d) for d in Department)


@pytest.mark.parametrize("role,dept,ok", [(Role.ADMINISTRATOR, None, True), (Role.MANAGEMENT, None, True), (Role.ADMINISTRATOR, Department.QUALITY, False),
                                          (Role.MANAGEMENT, Department.QUALITY, False), (Role.DEPARTMENT_USER, None, False),
                                          (Role.DEPARTMENT_USER, Department.QUALITY, True)])
def test_role_department_consistency(role, dept, ok):
    assert role_department_is_consistent(role, dept) is ok


def test_scope_is_immutable():
    scope = DepartmentScope.for_user(Role.DEPARTMENT_USER, Department.QUALITY)
    with pytest.raises(Exception):
        scope.departments = frozenset(Department)


def test_scope_filter_restricts_and_an_empty_scope_returns_nothing():
    engine = make_engine()
    tbl = table("t", column("dept"), column("n"))
    with Session(engine) as s:
        s.connection().exec_driver_sql("CREATE TABLE t (dept TEXT, n INTEGER)")
        s.connection().exec_driver_sql("INSERT INTO t VALUES ('PURCHASE',1),('QUALITY',2),('HELPDESK',3)")
        run = lambda scope: sorted(r.n for r in s.execute(scope_filter(select(tbl), tbl.c.dept, scope)))
        assert run(DepartmentScope.for_user(Role.DEPARTMENT_USER, Department.QUALITY)) == [2]
        assert run(DepartmentScope.for_user(Role.MANAGEMENT, None)) == [1, 2, 3]
        assert run(DepartmentScope.for_user(Role.DEPARTMENT_USER, None)) == []


def test_scoped_odoo_records_per_role():
    engine, clock = make_engine(), Clock()
    seed_users(engine, clock)
    with Session(engine) as s:
        get = lambda scope: {(r.model, r.odoo_id) for r in s.scalars(scoped_odoo_records(scope))}
        assert len(get(DepartmentScope.for_user(Role.MANAGEMENT, None))) == 10
        assert {m for m, _ in get(DepartmentScope.for_user(Role.DEPARTMENT_USER, Department.MAINTENANCE))} == {"maintenance.request"}
        assert get(DepartmentScope.for_user(Role.DEPARTMENT_USER, None)) == set()


def test_only_the_scope_module_and_sync_code_select_odoo_records():
    offenders = []
    for path in (ROOT / "app").rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        text = path.read_text()
        if re.search(r"select\(\s*OdooRecord|OdooRecord\.__table__|odoo_records", text) and not (rel.startswith("app/sync/") or rel in
                ("app/auth/scope.py", "app/models/sync.py")):
            offenders.append(rel)
    assert offenders == []


def test_http_layer_never_touches_odoo_records_directly():
    for path in (ROOT / "app" / "api").glob("*.py"):
        assert "OdooRecord" not in path.read_text() and "odoo_records" not in path.read_text(), path.name
