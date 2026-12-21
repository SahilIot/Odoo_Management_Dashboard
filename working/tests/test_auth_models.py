"""Database constraints and migration structure for the authentication tables (in-memory SQLite, offline)."""
import io
import re
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import service
from app.auth.roles import DEPARTMENT_NAMES, Department
from app.models.auth import AuditLog, DepartmentRecord, RevokedToken, User
from tests.auth_support import T0, fast_hasher, make_engine  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.usefixtures("fast_hasher")
EXACT_CONSTRAINT_NAMES = [
    "pk_departments", "ck_departments_ck_departments_code_valid",
    "pk_users", "ck_users_ck_users_username_normalized", "ck_users_ck_users_email_normalized",
    "ck_users_ck_users_role_valid", "ck_users_ck_users_department_matches_role",
    "ck_users_ck_users_counters_nonnegative", "fk_users_department_code_departments", "uq_users_username", "uq_users_email",
    "pk_revoked_tokens", "fk_revoked_tokens_user_id_users",
    "pk_audit_logs", "ck_audit_logs_ck_audit_logs_outcome_valid", "fk_audit_logs_actor_user_id_users",
    "fk_audit_logs_target_user_id_users"]
HASH = "$argon2id$v=19$m=8,t=1,p=1$c2FsdHNhbHQ$aGFzaGhhc2g"


def user(**kw):
    base = dict(username="alice", email=None, password_hash=HASH, role="management", department_code=None,
                created_at=T0, updated_at=T0)
    base.update(kw)
    return User(**base)


@pytest.fixture
def db():
    engine = make_engine()
    with Session(engine) as s:
        yield s
    engine.dispose()


def rejected(db, obj):
    db.add(obj)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_five_departments_with_stable_codes_are_seeded_idempotently(db):
    service.ensure_departments(db)
    rows = {r.code: r.name for r in db.scalars(select(DepartmentRecord))}
    assert rows == {d.value: n for d, n in DEPARTMENT_NAMES.items()}
    assert set(rows) == {"PURCHASE", "PROJECT", "MAINTENANCE", "QUALITY", "HELPDESK"}


def test_unknown_department_codes_cannot_exist(db):
    rejected(db, DepartmentRecord(code="FINANCE", name="Finance"))


def test_valid_users_for_each_role_are_accepted(db):
    db.add_all([user(username="adm", role="administrator"), user(username="mgr"),
                user(username="dep", role="department_user", department_code="QUALITY")])
    db.commit()
    assert db.scalar(select(User).where(User.username == "dep")).is_active is True


def test_usernames_are_unique(db):
    db.add(user()); db.commit()
    rejected(db, user(email="other@example.com"))


def test_emails_are_unique_but_optional(db):
    db.add_all([user(username="aaa1", email=None), user(username="aaa2", email=None), user(username="aaa3", email="x@example.com")])
    db.commit()
    rejected(db, user(username="aaa4", email="x@example.com"))


@pytest.mark.parametrize("name", ["Alice", "ALICE", "ab", ""])
def test_usernames_must_be_normalised_and_long_enough(db, name):
    rejected(db, user(username=name))


def test_emails_must_be_normalised(db):
    rejected(db, user(email="Mixed@Example.com"))


@pytest.mark.parametrize("kw", [
    {"role": "superuser"}, {"role": ""},
    {"role": "department_user", "department_code": None},            # department user needs a department
    {"role": "administrator", "department_code": "PURCHASE"},        # others must have none
    {"role": "management", "department_code": "QUALITY"},
    {"role": "department_user", "department_code": "NOPE"},          # foreign key
    {"failed_login_count": -1}, {"token_version": -1}])
def test_role_department_and_counter_constraints(db, kw):
    rejected(db, user(**kw))


def test_password_hash_and_timestamps_are_required(db):
    rejected(db, user(password_hash=None))
    u = user(username="stamped"); u.created_at = None; u.updated_at = None   # defaults fill the timestamps
    db.add(u); db.commit()
    assert u.created_at is not None and u.updated_at is not None


def test_audit_logs_validate_outcome_and_foreign_keys(db):
    rejected(db, AuditLog(occurred_at=T0, event_type="x", outcome="maybe"))
    rejected(db, AuditLog(occurred_at=T0, event_type="x", outcome="failure", actor_user_id=999))
    db.add(AuditLog(occurred_at=T0, event_type="login_failure", outcome="failure", detail={"reason": "unknown_user"}))
    db.commit()


def test_revoked_tokens_need_a_real_user(db):
    rejected(db, RevokedToken(jti="j" * 16, user_id=999, expires_at=T0, revoked_at=T0))


def test_the_database_never_holds_a_plaintext_password(db):
    created = service.create_user(db, None, bootstrap=True, username="bob.admin", email=None,
                                  password="Plaintext-Never-Stored-1", role="administrator", department=None, now=T0)
    stored = db.scalar(select(User.password_hash).where(User.id == created.id))
    assert stored.startswith("$argon2id$") and "Plaintext-Never-Stored-1" not in stored


# ---- migration structure --------------------------------------------------------------------------------------------------
def _offline_sql():
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.cmd_opts = type("O", (), {"x": ["dialect=postgresql"]})()
    buf = io.StringIO()
    with redirect_stdout(buf):
        command.upgrade(cfg, "head", sql=True)
    return buf.getvalue()


def test_offline_postgresql_sql_for_the_authentication_migration():
    sql = _offline_sql()
    for table in ("departments", "users", "revoked_tokens", "audit_logs"):
        assert f"CREATE TABLE {table}" in sql
    assert sql.count("INSERT INTO departments") == 5
    assert "INSERT INTO users" not in sql and "INSERT INTO audit_logs" not in sql   # no account is ever created by a migration
    # Exact names as PostgreSQL will store them. The doubled "ck_<table>_ck_<table>_..." form comes from the naming
    # convention prefixing names that already carry the prefix; migration 0001 behaves the same, so it is pinned here.
    for name in EXACT_CONSTRAINT_NAMES:
        assert re.search(rf"CONSTRAINT {name} ", sql), name
    constraint_names = re.findall(r"CONSTRAINT (\w+) ", sql[sql.index("CREATE TABLE departments"):sql.index("CREATE TABLE picking_ready_tracking")])
    assert sorted(constraint_names) == sorted(EXACT_CONSTRAINT_NAMES)
    assert "JSONB" in sql and "TIMESTAMP WITH TIME ZONE" in sql
    assert "version_num='0003'" in sql and "'0002'" in sql and "'0001'" in sql   # head is now 0003 (Ready tracking)


def test_migration_seed_matches_the_code_and_creates_no_users():
    text = (ROOT / "migrations" / "versions" / "0002_auth_tables.py").read_text()
    seeded = re.findall(r'\("([A-Z]+)", "([A-Za-z]+)"\)', text)
    assert dict(seeded) == {d.value: n for d, n in DEPARTMENT_NAMES.items()}
    assert text.count("bulk_insert") == 1 and "password" not in text.lower().replace("password_hash", "")
    assert 'down_revision = "0001"' in text
