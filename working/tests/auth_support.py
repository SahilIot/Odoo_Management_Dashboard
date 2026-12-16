"""Shared helpers for the authentication tests. Everything is a throw-away SQLite file and fakes; no network, no PostgreSQL."""
import shutil
import tempfile
import threading
import weakref
from datetime import datetime, timedelta, timezone

import pytest
from argon2 import PasswordHasher
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

import app.models.auth  # noqa: F401
import app.models.sync  # noqa: F401
from app import server
from app.api.deps import get_scope, require_department_access, get_session
from app.auth import passwords, service
from app.auth.roles import Department
from app.auth.scope import MODEL_DEPARTMENT, scoped_odoo_records
from app.core.settings import load_dashboard_settings
from app.db.base import Base
from app.models.auth import AuditLog
from app.models.sync import OdooRecord

JWT_SECRET = "x" * 8 + "abcdefghijklmnopqrstuvwxyz0123456789"
DB_URL = "postgresql+psycopg://dashboard_app@localhost:5432/odoo_dashboard_dev"
T0 = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
ADMIN_PW = "Admin-Password-Correct-1"
MGMT_PW = "Mgmt-Password-Correct-2"
USER_PW = "User-Password-Correct-3"
WEAK_PW = "short"


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now = self.now + timedelta(**kw)


@pytest.fixture
def fast_hasher(monkeypatch):
    """Cheap Argon2id parameters so the many hashes in the tests stay fast. Production code is not changed."""
    monkeypatch.setattr(passwords, "_HASHER", PasswordHasher(time_cost=1, memory_cost=8, parallelism=1))
    monkeypatch.setattr(passwords, "_DUMMY_HASH", None)


TEST_DB_PREFIX = "dash_test_db_"
_live_dirs: set[str] = set()                     # directories of temporary test databases that still exist (see remove_test_db)
_live_lock = threading.Lock()


def remove_test_db(directory: str) -> None:
    """Delete one temporary database directory. Safe to call more than once."""
    shutil.rmtree(directory, ignore_errors=True)
    with _live_lock:
        _live_dirs.discard(directory)


def make_engine():
    """A fresh, isolated SQLite database in its own temporary directory, with ordinary connection pooling.

    Every request gets its OWN DBAPI connection (a QueuePool), exactly like the PostgreSQL engine in production, so concurrent
    requests from the desktop worker threads never share one sqlite3 connection. WAL plus a generous busy timeout let those
    connections read and write at the same time. The directory is removed when the engine is disposed, when the engine object
    is garbage collected, and (at the latest) when the interpreter exits."""
    directory = tempfile.mkdtemp(prefix=TEST_DB_PREFIX)
    with _live_lock:
        _live_dirs.add(directory)
    engine = create_engine(f"sqlite:///{directory}/test.sqlite3", poolclass=QueuePool, pool_size=8, max_overflow=16,
                           connect_args={"check_same_thread": False, "timeout": 30})
    engine.test_db_directory = directory
    weakref.finalize(engine, remove_test_db, directory)                      # also runs at interpreter exit
    event.listen(engine, "engine_disposed", lambda _engine: remove_test_db(directory))

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA journal_mode=WAL")
        dbapi_connection.execute("PRAGMA busy_timeout=30000")
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine) as s:
        service.ensure_departments(s)
    return engine


def settings():
    return load_dashboard_settings({"DASHBOARD_JWT_SECRET": JWT_SECRET, "DASHBOARD_DEV_DATABASE_URL": DB_URL})


def seed_users(engine, clock):
    """admin, management and one department user per department. Returns {name: id}."""
    ids = {}
    with Session(engine, expire_on_commit=False) as s:
        admin = service.create_user(s, None, bootstrap=True, username="admin.one", email="Admin@Example.com",
                                    password=ADMIN_PW, role="administrator", department=None, now=clock())
        ids["admin.one"] = admin.id
        from app.auth.service import Principal
        from app.auth.roles import Role
        actor = Principal(admin.id, admin.username, Role.ADMINISTRATOR, None, "j" * 12, clock() + timedelta(hours=1))
        ids["mgr.one"] = service.create_user(s, actor, username="mgr.one", email=None, password=MGMT_PW,
                                             role="management", department=None, now=clock()).id
        for dept in Department:
            name = f"{dept.value.lower()}.user"
            ids[name] = service.create_user(s, actor, username=name, email=None, password=USER_PW,
                                            role="department_user", department=dept.value, now=clock()).id
        for model, dept in MODEL_DEPARTMENT.items():
            for n in (1, 2):
                s.add(OdooRecord(source_environment="TEST", model=model, odoo_id=n, data={"name": f"{dept.value}-{n}"},
                                 first_seen_at=clock(), last_synced_at=clock()))
        s.commit()
    return ids


class Env:
    def __init__(self, engine_factory=None, ttl=900):
        self.clock = Clock()
        self.engine = make_engine()
        self.ids = seed_users(self.engine, self.clock)
        self.app = server.create_app(settings(), engine_factory=engine_factory or (lambda url: self.engine),
                                     clock=self.clock, token_ttl_seconds=ttl)
        # throw-away routes proving department scoping end to end (no business endpoints are shipped)
        self.app.add_api_route("/t/departments/{department_code}", lambda department_code=Depends(require_department_access): {"department": department_code.value},
                               methods=["GET"])

        def scoped(scope=Depends(get_scope), session=Depends(get_session)):
            return sorted((r.model, r.odoo_id) for r in session.scalars(scoped_odoo_records(scope)))

        self.app.add_api_route("/t/records", scoped, methods=["GET"])
        self.client = TestClient(self.app)

    def login(self, username, password):
        return self.client.post("/auth/login", json={"username": username, "password": password})

    def token(self, username, password):
        r = self.login(username, password)
        assert r.status_code == 200, r.text
        return r.json()["access_token"]

    def headers(self, username, password):
        return {"Authorization": "Bearer " + self.token(username, password)}

    def audit(self, event_type=None):
        with Session(self.engine) as s:
            stmt = select(AuditLog).order_by(AuditLog.id)
            rows = list(s.scalars(stmt))
        return [r for r in rows if event_type is None or r.event_type == event_type]

    def user(self, username):
        from app.models.auth import User
        with Session(self.engine) as s:
            return s.scalars(select(User).where(User.username == username)).one()
