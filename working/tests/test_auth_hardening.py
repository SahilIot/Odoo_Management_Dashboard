"""Regression tests for the Phase 4 review fixes: M1 (bootstrap lock), M2 (last active administrator),
L2 (production refusal uses DASHBOARD_ENV) and L3 (JWT subject validation). L1 lives in test_auth_models.py.

COVERAGE LIMIT: everything here runs on SQLite with mocks. It proves ordering, wiring and the single-threaded
"last active administrator" rules. It does NOT prove PostgreSQL's advisory lock actually serialises two real
concurrent transactions; that can only be verified against a live PostgreSQL (see the final report).
"""
import re
from pathlib import Path
from types import SimpleNamespace

import jwt
import pytest
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from app.auth import locks, service, tokens
from app.auth.service import AuthenticationFailed, Conflict, Principal
from app.auth.roles import Role
from app.models.auth import AuditLog, User
from tests.auth_support import ADMIN_PW, JWT_SECRET, T0, USER_PW, Clock, Env, fast_hasher, make_engine, seed_users  # noqa: F401
from tests.test_auth_bootstrap import PW, Run

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.usefixtures("fast_hasher")
ADMIN2_PW = "Second-Admin-Password-7"


# ---- the lock helper --------------------------------------------------------------------------------------------------------
class _FakeSession:
    def __init__(self, dialect):
        self.calls, self._dialect = [], dialect

    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name=self._dialect))

    def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params))


def test_postgresql_gets_a_transaction_level_advisory_lock_with_the_fixed_key():
    s = _FakeSession("postgresql")
    assert locks.lock_administrators(s) is True
    [(sql, params)] = s.calls
    assert sql == "SELECT pg_advisory_xact_lock(:key)" and params == {"key": locks.ADMIN_ROSTER_LOCK_KEY}
    assert isinstance(locks.ADMIN_ROSTER_LOCK_KEY, int) and 0 < locks.ADMIN_ROSTER_LOCK_KEY < 2 ** 63


def test_other_databases_take_no_lock_and_say_so():
    s = _FakeSession("sqlite")
    assert locks.lock_administrators(s) is False and s.calls == []


def test_the_lock_is_transaction_level_never_session_level():
    text = (ROOT / "app" / "auth" / "locks.py").read_text()
    assert "pg_advisory_xact_lock" in text and "pg_advisory_lock" not in text.replace("pg_advisory_xact_lock", "")
    assert "pg_try_advisory" not in text and "isolation_level" not in (ROOT / "app" / "db" / "session.py").read_text()


def test_one_mechanism_one_key_used_by_bootstrap_and_administrator_updates():
    service_src = (ROOT / "app" / "auth" / "service.py").read_text()
    boot_src = (ROOT / "scripts" / "bootstrap_first_admin.py").read_text()
    assert "from app.auth.locks import lock_administrators" in service_src and "from app.auth.locks import lock_administrators" in boot_src
    assert service.lock_administrators is locks.lock_administrators
    owners = [p.relative_to(ROOT).as_posix() for base in ("app", "scripts") for p in (ROOT / base).rglob("*.py")
              if "pg_advisory" in p.read_text() or "ADMIN_ROSTER_LOCK_KEY" in p.read_text()]
    assert owners == ["app/auth/locks.py"]


# ---- M1: bootstrap ----------------------------------------------------------------------------------------------------------
def test_bootstrap_locks_before_checking_and_commits_while_still_holding_it(monkeypatch):
    log = []
    real_lock, real_count = locks.lock_administrators, service.active_administrator_count
    monkeypatch.setattr(locks, "lock_administrators", lambda s: (log.append("lock"), real_lock(s))[1])
    monkeypatch.setattr(service, "active_administrator_count", lambda s, **k: (log.append("count"), real_count(s, **k))[1])
    engine = make_engine()                                   # its own set-up commits happen before we start recording
    listener = lambda session: log.append("commit")
    event.listen(Session, "after_commit", listener)
    try:
        r = Run(engine=engine)
    finally:
        event.remove(Session, "after_commit", listener)
    assert r.code == 0
    assert log[0] == "lock" and log[1] == "count"          # nothing is checked or committed before the lock
    assert "commit" not in log[:2] and log.count("commit") >= 1
    assert len(r.users()) == 1


def test_bootstrap_lock_failure_creates_nothing(monkeypatch):
    def boom(session):
        raise RuntimeError("canceling statement due to statement timeout")
    monkeypatch.setattr(locks, "lock_administrators", boom)
    r = Run()
    assert r.code == 4 and r.users() == [] and "details withheld" in r.err.getvalue() and r.disposed
    assert "statement timeout" not in r.err.getvalue()


def test_a_second_bootstrap_after_the_first_is_refused():
    engine = make_engine()
    first = Run(engine=engine)
    second = Run(engine=engine, answers=("another.admin", ""))
    assert (first.code, second.code) == (0, 3) and len(second.users()) == 1
    assert "active administrator already exists" in second.err.getvalue()


def test_recovery_when_only_inactive_administrators_exist():
    engine, clock = make_engine(), Clock()
    ids = seed_users(engine, clock)
    with Session(engine) as s:
        s.get(User, ids["admin.one"]).is_active = False
        s.commit()
    r = Run(engine=engine, answers=("rescue.admin", ""))
    assert r.code == 0 and "recovery" in r.err.getvalue().lower() and "rescue.admin" in r.out.getvalue()
    with Session(engine) as s:
        assert s.scalar(select(User.is_active).where(User.username == "admin.one")) is False      # old account untouched
        assert service.active_administrator_count(s) == 1


# ---- M2: last active administrator ------------------------------------------------------------------------------------------
@pytest.fixture
def two_admins():
    engine, clock = make_engine(), Clock()
    ids = seed_users(engine, clock)
    session = Session(engine, expire_on_commit=False)
    a = Principal(ids["admin.one"], "admin.one", Role.ADMINISTRATOR, None, "j" * 12, T0)
    second = service.create_user(session, a, username="admin.two", email=None, password=ADMIN2_PW, role="administrator",
                                 department=None, now=clock())
    b = Principal(second.id, "admin.two", Role.ADMINISTRATOR, None, "k" * 12, T0)
    yield session, clock, ids, a, b
    session.close()
    engine.dispose()


def test_one_of_two_administrators_can_be_deactivated_or_demoted(two_admins):
    session, clock, ids, a, b = two_admins
    service.update_user(session, a, b.user_id, now=clock(), is_active=False)
    service.update_user(session, a, b.user_id, now=clock(), is_active=True)
    service.update_user(session, a, b.user_id, now=clock(), role="management")
    assert service.active_administrator_count(session) == 1


def test_mutual_demotion_leaves_one_administrator(two_admins):
    """Sequential model of the race: whichever commits second finds the other already gone and is refused."""
    session, clock, ids, a, b = two_admins
    service.update_user(session, a, b.user_id, now=clock(), is_active=False)          # A deactivates B
    with pytest.raises(Conflict) as e:                                                # B's request (stale principal) arrives next
        service.update_user(session, b, a.user_id, now=clock(), role="management")
    assert str(e.value) == "At least one active administrator must remain."
    with pytest.raises(Conflict):
        service.update_user(session, b, a.user_id, now=clock(), is_active=False)
    assert service.active_administrator_count(session) == 1
    assert session.get(User, a.user_id).role == "administrator" and session.get(User, a.user_id).is_active


def test_a_refused_change_writes_nothing_and_keeps_tokens_valid(two_admins):
    session, clock, ids, a, b = two_admins
    service.update_user(session, a, b.user_id, now=clock(), is_active=False)
    version = session.get(User, a.user_id).token_version
    count = session.scalar(select(func.count()).select_from(AuditLog))
    with pytest.raises(Conflict):
        service.update_user(session, b, a.user_id, now=clock(), is_active=False, role="management")
    session.rollback()
    assert session.get(User, a.user_id).token_version == version
    assert session.scalar(select(func.count()).select_from(AuditLog)) == count


def test_changing_an_inactive_administrator_is_always_allowed(two_admins):
    session, clock, ids, a, b = two_admins
    service.update_user(session, a, b.user_id, now=clock(), is_active=False)
    service.update_user(session, a, b.user_id, now=clock(), role="management")        # inactive B is not counted
    assert session.get(User, b.user_id).role == "management"


def test_other_changes_to_the_last_administrator_are_not_blocked(two_admins):
    session, clock, ids, a, b = two_admins
    service.update_user(session, a, b.user_id, now=clock(), is_active=False)
    service.update_user(session, b, a.user_id, now=clock(), email="keep@example.com")     # email only: no role/status change
    assert session.get(User, a.user_id).email == "keep@example.com"


def test_the_lock_is_taken_for_every_role_or_status_change_and_for_new_administrators(two_admins, monkeypatch):
    session, clock, ids, a, b = two_admins
    log = []
    real_count = service.active_administrator_count
    monkeypatch.setattr(service, "lock_administrators", lambda s: log.append("lock"))
    monkeypatch.setattr(service, "active_administrator_count", lambda s, **k: (log.append("count"), real_count(s, **k))[1])
    service.update_user(session, a, ids["purchase.user"], now=clock(), is_active=False)
    assert log == ["lock"]                                                    # not an administrator: no count needed
    log.clear()
    service.update_user(session, a, b.user_id, now=clock(), role="management")
    assert log == ["lock", "count"]                                           # lock BEFORE the count
    log.clear()
    service.update_user(session, a, ids["quality.user"], now=clock(), role="management")
    assert log[0] == "lock"
    log.clear()
    service.update_user(session, a, ids["mgr.one"], now=clock(), email="m@example.com")
    service.update_user(session, a, ids["mgr.one"], now=clock(), password="Another-Long-Password-9")
    assert log == []                                                          # email / password changes do not touch the roster
    service.create_user(session, a, username="more.admin", email=None, password=ADMIN2_PW, role="administrator", department=None, now=clock())
    assert log == ["lock"]
    log.clear()
    service.create_user(session, a, username="more.mgr", email=None, password=ADMIN2_PW, role="management", department=None, now=clock())
    assert log == []


def test_http_administrator_changes_follow_the_active_administrator_rule():
    env = Env()
    h = env.headers("admin.one", ADMIN_PW)
    r = env.client.post("/admin/users", headers=h, json={"username": "admin.two", "password": ADMIN2_PW, "role": "administrator"})
    assert r.status_code == 201
    h2 = env.headers("admin.two", ADMIN2_PW)
    assert env.client.patch(f"/admin/users/{env.ids['admin.one']}", headers=h2, json={"is_active": False}).status_code == 200
    assert env.client.get("/auth/me", headers=h).status_code == 401                    # the deactivated admin's token is dead
    r = env.client.patch(f"/admin/users/{env.ids['admin.one']}", headers=h2, json={"role": "management"})
    assert r.status_code == 200                      # admin.one is inactive, so admin.two (active) remains the administrator
    env.engine.dispose()


def test_the_api_cannot_reach_zero_active_administrators_by_any_path():
    env = Env()
    h = env.headers("admin.one", ADMIN_PW)
    env.client.post("/admin/users", headers=h, json={"username": "admin.two", "password": ADMIN2_PW, "role": "administrator"})
    h2 = env.headers("admin.two", ADMIN2_PW)
    env.client.patch(f"/admin/users/{env.ids['admin.one']}", headers=h2, json={"is_active": False})
    two_id = env.user("admin.two").id
    for body in ({"role": "management"}, {"is_active": False}):
        assert env.client.patch(f"/admin/users/{two_id}", headers=h2, json=body).status_code == 403      # self-modification blocked
    with Session(env.engine) as s:
        assert service.active_administrator_count(s) == 1
    env.engine.dispose()


# ---- L2: production refusal uses the real variable --------------------------------------------------------------------------
@pytest.mark.parametrize("value", ["production", "Production", " PRODUCTION "])
def test_dashboard_env_production_is_refused_with_the_production_message(value):
    from tests.test_auth_bootstrap import env_vars
    r = Run(environ=env_vars(DASHBOARD_ENV=value))
    assert r.code == 3 and "Production is refused" in r.err.getvalue()
    assert r.prompts == [] and r.pw_prompts == [] and not hasattr(r, "url") and r.users() == []


def test_production_database_variable_is_refused_even_in_development():
    from tests.test_auth_bootstrap import env_vars
    r = Run(environ=env_vars(DASHBOARD_PROD_DATABASE_URL="postgresql+psycopg://u@localhost/prod"))
    assert r.code == 3 and r.prompts == [] and not hasattr(r, "url")


def test_the_misspelled_variable_is_a_configuration_error_not_a_production_check():
    from tests.test_auth_bootstrap import env_vars
    r = Run(environ=env_vars(DASHBOARD_ENVIRONMENT="production"))
    assert r.code == 2 and "Unknown dashboard setting" in r.err.getvalue() and r.prompts == []


# ---- L3: JWT subject ----------------------------------------------------------------------------------------------------------
def signed(sub, now=T0):
    iat = int(now.timestamp())
    payload = {"sub": sub, "jti": "j" * 16, "tv": 0, "iss": tokens.ISSUER, "aud": tokens.AUDIENCE, "iat": iat, "exp": iat + 600}
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


BAD_SUBJECTS = ["²", "³", "٣", "５", "-1", "+1", " 5", "5 ", "5\n", "", "0x10", "1_0", "1.0", "9" * 20, str(2 ** 63), "abc", "1e3"]


@pytest.mark.parametrize("sub", BAD_SUBJECTS)
def test_malformed_signed_subjects_are_token_errors(sub):
    with pytest.raises(tokens.TokenError):
        tokens.decode_token(JWT_SECRET, signed(sub), now=T0)


@pytest.mark.parametrize("sub,expected", [("0", 0), ("1", 1), ("0042", 42), (str(2 ** 63 - 1), 2 ** 63 - 1)])
def test_ascii_decimal_subjects_are_accepted(sub, expected):
    assert tokens.decode_token(JWT_SECRET, signed(sub), now=T0).user_id == expected


@pytest.mark.parametrize("sub", BAD_SUBJECTS + ["9999", str(2 ** 63 - 1)])
def test_http_returns_401_never_500_for_signed_tokens_with_odd_subjects(sub):
    env = Env()
    r = env.client.get("/auth/me", headers={"Authorization": f"Bearer {signed(sub, env.clock())}"})
    assert r.status_code == 401 and r.json() == {"detail": "Not authenticated"}
    env.engine.dispose()


def test_non_string_subject_types_are_rejected():
    for sub in (5, 5.0, None, True, [1]):
        iat = int(T0.timestamp())
        payload = {"sub": sub, "jti": "j" * 16, "tv": 0, "iss": tokens.ISSUER, "aud": tokens.AUDIENCE, "iat": iat, "exp": iat + 600}
        with pytest.raises(tokens.TokenError):
            tokens.decode_token(JWT_SECRET, jwt.encode(payload, JWT_SECRET, algorithm="HS256"), now=T0)


def test_http_409_for_a_stale_administrator_trying_to_remove_the_last_active_one():
    """get_principal is overridden to model a request authenticated just before the other change committed."""
    from app.api.deps import get_principal
    env = Env()
    h = env.headers("admin.one", ADMIN_PW)
    env.client.post("/admin/users", headers=h, json={"username": "admin.two", "password": ADMIN2_PW, "role": "administrator"})
    two = env.user("admin.two")
    env.client.patch(f"/admin/users/{two.id}", headers=h, json={"is_active": False})              # admin.one deactivates admin.two
    stale = Principal(two.id, "admin.two", Role.ADMINISTRATOR, None, "z" * 12, T0)
    env.app.dependency_overrides[get_principal] = lambda: stale
    for body in ({"role": "management"}, {"is_active": False}):
        r = env.client.patch(f"/admin/users/{env.ids['admin.one']}", json=body)
        assert r.status_code == 409 and r.json() == {"detail": "At least one active administrator must remain."}
    assert env.user("admin.one").role == "administrator" and env.user("admin.one").is_active
    env.engine.dispose()
