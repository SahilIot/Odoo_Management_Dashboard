"""Login, lockout, token resolution, logout, user management and audit behaviour at service level."""
import json
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import audit, service, tokens
from app.auth.roles import Role
from app.auth.service import (MAX_FAILED_ATTEMPTS, LOCKOUT_DURATION, AuthenticationFailed, Conflict, NotFound,
                              PermissionDenied, Principal, ValidationFailed)
from app.models.auth import AuditLog, RevokedToken, User
from tests.auth_support import ADMIN_PW, JWT_SECRET, T0, USER_PW, Clock, fast_hasher, make_engine, seed_users  # noqa: F401

pytestmark = pytest.mark.usefixtures("fast_hasher")


@pytest.fixture
def env():
    engine, clock = make_engine(), Clock()
    ids = seed_users(engine, clock)
    session = Session(engine, expire_on_commit=False)
    yield session, clock, ids
    session.close()
    engine.dispose()


def login(session, clock, name="purchase.user", pw=USER_PW):
    return service.authenticate(session, username=name, password=pw, secret=JWT_SECRET, now=clock())


def principal(session, clock, name="admin.one", pw=ADMIN_PW):
    return service.resolve_principal(session, secret=JWT_SECRET, token=login(session, clock, name, pw).access_token, now=clock())


def events(session, kind=None):
    session.expire_all()
    rows = list(session.scalars(select(AuditLog).order_by(AuditLog.id)))
    return [r for r in rows if kind is None or r.event_type == kind]


# ---- login -------------------------------------------------------------------------------------------------------------------
def test_login_success_issues_a_token_resets_counters_and_audits(env):
    session, clock, ids = env
    u = session.get(User, ids["purchase.user"]); u.failed_login_count = 3; session.commit()
    result = login(session, clock)
    assert result.expires_in == 900 and tokens.decode_token(JWT_SECRET, result.access_token, now=clock()).user_id == ids["purchase.user"]
    u = session.get(User, ids["purchase.user"])
    assert u.failed_login_count == 0 and u.last_login_at == clock() and u.locked_until is None
    ev = events(session, "login_success")
    assert len(ev) == 1 and ev[0].actor_user_id == ids["purchase.user"] and ev[0].outcome == "success"


def test_username_is_normalised_on_login(env):
    session, clock, _ = env
    assert login(session, clock, "  PURCHASE.User ").user.username == "purchase.user"


@pytest.mark.parametrize("name,pw", [("purchase.user", "wrong-password-1"), ("nobody.here", USER_PW), ("", USER_PW), (None, USER_PW),
                                     ("x" * 500, USER_PW), ("bad name!", USER_PW), ("purchase.user", None), ("purchase.user", ""),
                                     ("purchase.user", "p" * 5000)])
def test_every_failure_raises_the_same_generic_error(env, name, pw):
    session, clock, _ = env
    with pytest.raises(AuthenticationFailed) as e:
        service.authenticate(session, username=name, password=pw, secret=JWT_SECRET, now=clock())
    assert str(e.value) == ""
    assert events(session, "login_failure")


def test_failed_login_audit_for_unknown_users_stores_no_username_or_password(env):
    session, clock, _ = env
    typed_password_as_username = "Hunter2-Hunter2-Hunter2"
    with pytest.raises(AuthenticationFailed):
        service.authenticate(session, username=typed_password_as_username, password="x", secret=JWT_SECRET, now=clock())
    row = events(session, "login_failure")[-1]
    assert row.target_user_id is None and row.detail == {"reason": "unknown_user"}
    assert typed_password_as_username not in json.dumps([r.detail for r in events(session)])


def test_wrong_password_counts_and_locks_on_the_fifth_failure(env):
    session, clock, ids = env
    for i in range(MAX_FAILED_ATTEMPTS - 1):
        with pytest.raises(AuthenticationFailed):
            login(session, clock, pw="wrong-password-1")
        assert session.get(User, ids["purchase.user"]).failed_login_count == i + 1
        assert session.get(User, ids["purchase.user"]).locked_until is None
    with pytest.raises(AuthenticationFailed):
        login(session, clock, pw="wrong-password-1")
    u = session.get(User, ids["purchase.user"])
    assert u.locked_until == clock() + LOCKOUT_DURATION and u.failed_login_count == 0
    assert events(session, "login_failure")[-1].detail == {"reason": "bad_password", "locked": True}


def test_correct_password_is_refused_while_locked_and_does_not_extend_the_lock(env):
    session, clock, ids = env
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(AuthenticationFailed):
            login(session, clock, pw="wrong-password-1")
    locked_until = session.get(User, ids["purchase.user"]).locked_until
    clock.advance(minutes=14, seconds=59)
    with pytest.raises(AuthenticationFailed):
        login(session, clock)
    assert events(session, "login_failure")[-1].detail == {"reason": "locked"}
    assert session.get(User, ids["purchase.user"]).locked_until == locked_until


def test_lock_expires_and_a_good_login_clears_everything(env):
    session, clock, ids = env
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(AuthenticationFailed):
            login(session, clock, pw="wrong-password-1")
    clock.advance(minutes=15, seconds=1)
    assert login(session, clock).access_token
    u = session.get(User, ids["purchase.user"])
    assert u.locked_until is None and u.failed_login_count == 0


def test_failures_below_the_threshold_do_not_lock_and_success_resets_the_count(env):
    session, clock, ids = env
    for _ in range(MAX_FAILED_ATTEMPTS - 1):
        with pytest.raises(AuthenticationFailed):
            login(session, clock, pw="wrong-password-1")
    login(session, clock)
    with pytest.raises(AuthenticationFailed):
        login(session, clock, pw="wrong-password-1")
    assert session.get(User, ids["purchase.user"]).failed_login_count == 1


def test_lockout_is_per_account(env):
    session, clock, _ = env
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(AuthenticationFailed):
            login(session, clock, pw="wrong-password-1")
    assert login(session, clock, "quality.user").access_token


def test_inactive_accounts_cannot_log_in_even_with_the_right_password(env):
    session, clock, ids = env
    admin = principal(session, clock)
    service.update_user(session, admin, ids["purchase.user"], now=clock(), is_active=False)
    with pytest.raises(AuthenticationFailed):
        login(session, clock)
    assert events(session, "login_failure")[-1].detail == {"reason": "inactive"}


# ---- tokens / principal / logout --------------------------------------------------------------------------------------------
def test_principal_reflects_the_database_role_and_department(env):
    session, clock, ids = env
    p = principal(session, clock, "quality.user", USER_PW)
    assert (p.user_id, p.role.value, p.department.value) == (ids["quality.user"], "department_user", "QUALITY")
    assert p.scope.departments == frozenset({p.department})


def test_expired_and_foreign_tokens_are_rejected(env):
    session, clock, _ = env
    token = login(session, clock).access_token
    clock.advance(seconds=900 + tokens.LEEWAY_SECONDS)
    with pytest.raises(AuthenticationFailed):
        service.resolve_principal(session, secret=JWT_SECRET, token=token, now=clock())
    with pytest.raises(AuthenticationFailed):
        service.resolve_principal(session, secret="z" * 8 + "abcdefghijklmnopqrstuvwxyz0123456789", token=token, now=T0)


def test_tokens_die_when_the_account_is_deactivated_changed_or_deleted(env):
    session, clock, ids = env
    admin = principal(session, clock)
    for change in ({"is_active": False}, {"role": "management"}, {"password": "A-Brand-New-Password-7"}):
        token = login(session, clock, "mgr.one", "Mgmt-Password-Correct-2").access_token if not change.get("password") else None
        target = ids["mgr.one"]
        token = service.authenticate(session, username="mgr.one", password="Mgmt-Password-Correct-2" if "password" not in change else "Mgmt-Password-Correct-2",
                                     secret=JWT_SECRET, now=clock()).access_token if True else None
        assert service.resolve_principal(session, secret=JWT_SECRET, token=token, now=clock())
        if "role" in change:
            change = {"role": "administrator"}
        service.update_user(session, admin, target, now=clock(), **change)
        with pytest.raises(AuthenticationFailed):
            service.resolve_principal(session, secret=JWT_SECRET, token=token, now=clock())
        service.update_user(session, admin, target, now=clock(), is_active=True, **({"role": "management"} if "role" in change else {}))
        # restore a known password for the next loop
        service.update_user(session, admin, target, now=clock(), password="Mgmt-Password-Correct-2")


def test_logout_revokes_the_token_and_is_idempotent(env):
    session, clock, ids = env
    token = login(session, clock).access_token
    p = service.resolve_principal(session, secret=JWT_SECRET, token=token, now=clock())
    service.logout(session, p, now=clock())
    service.logout(session, p, now=clock())
    assert session.scalars(select(RevokedToken)).all()[0].jti == p.token_jti
    assert len(session.scalars(select(RevokedToken)).all()) == 1
    with pytest.raises(AuthenticationFailed):
        service.resolve_principal(session, secret=JWT_SECRET, token=token, now=clock())
    assert login(session, clock).access_token       # logging in again still works
    assert len(events(session, "logout")) == 2


def test_expired_revocations_are_purged_on_login(env):
    session, clock, _ = env
    token = login(session, clock).access_token
    service.logout(session, service.resolve_principal(session, secret=JWT_SECRET, token=token, now=clock()), now=clock())
    clock.advance(hours=1)
    login(session, clock)
    assert session.scalars(select(RevokedToken)).all() == []


# ---- user management ---------------------------------------------------------------------------------------------------------
def create(session, clock, actor, **kw):
    args = dict(username="new.user", email=None, password="New-User-Password-4", role="management", department=None, now=clock())
    args.update(kw)
    return service.create_user(session, actor, **args)


def test_create_user_hashes_the_password_audits_and_never_stores_secrets(env):
    session, clock, _ = env
    admin = principal(session, clock)
    u = create(session, clock, admin, username="  New.User ", email=" New@Example.COM ", role="department_user", department="QUALITY")
    assert (u.username, u.email, u.department_code, u.role) == ("new.user", "new@example.com", "QUALITY", "department_user")
    assert u.password_hash.startswith("$argon2id$") and "New-User-Password-4" not in u.password_hash
    row = events(session, "user_created")[-1]
    assert row.actor_user_id == admin.user_id and row.target_user_id == u.id and row.detail == {"role": "department_user", "department": "QUALITY"}


@pytest.mark.parametrize("kw,exc", [
    ({"username": "ab"}, ValidationFailed), ({"username": "Bad Name"}, ValidationFailed), ({"username": None}, ValidationFailed),
    ({"email": "nope"}, ValidationFailed), ({"email": "a@b"}, ValidationFailed), ({"email": 5}, ValidationFailed),
    ({"password": "short"}, ValidationFailed), ({"password": "new.user-password-1"}, ValidationFailed), ({"password": None}, ValidationFailed),
    ({"role": "root"}, ValidationFailed), ({"role": None}, ValidationFailed),
    ({"role": "department_user"}, ValidationFailed), ({"role": "management", "department": "QUALITY"}, ValidationFailed),
    ({"role": "department_user", "department": "FINANCE"}, ValidationFailed),
    ({"username": "purchase.user"}, Conflict), ({"email": "admin@example.com"}, Conflict)])
def test_create_user_validation_and_conflicts(env, kw, exc):
    session, clock, _ = env
    with pytest.raises(exc):
        create(session, clock, principal(session, clock), **kw)
    assert session.scalar(select(User).where(User.username == "new.user")) is None


def test_non_administrators_cannot_manage_users(env):
    session, clock, ids = env
    for name, pw in (("mgr.one", "Mgmt-Password-Correct-2"), ("purchase.user", USER_PW)):
        p = principal(session, clock, name, pw)
        with pytest.raises(PermissionDenied):
            create(session, clock, p)
        with pytest.raises(PermissionDenied):
            service.update_user(session, p, ids["quality.user"], now=clock(), is_active=False)
        with pytest.raises(PermissionDenied):
            service.list_users(session, p, limit=10, offset=0)
        with pytest.raises(PermissionDenied):
            service.list_departments(session, p)
    with pytest.raises(PermissionDenied):
        create(session, clock, None)                    # no actor and not a bootstrap


def test_update_role_department_and_status_are_audited_and_invalidate_tokens(env):
    session, clock, ids = env
    admin = principal(session, clock)
    u = session.get(User, ids["purchase.user"]); before = u.token_version
    service.update_user(session, admin, ids["purchase.user"], now=clock(), department="PROJECT")
    assert events(session, "department_changed")[-1].detail == {"old_department": "PURCHASE", "new_department": "PROJECT"}
    service.update_user(session, admin, ids["purchase.user"], now=clock(), role="management")
    u = session.get(User, ids["purchase.user"])
    assert (u.role, u.department_code) == ("management", None)            # leaving the department role clears the department
    assert events(session, "role_changed")[-1].detail == {"old_role": "department_user", "new_role": "management"}
    assert [e.detail for e in events(session, "department_changed")][-1] == {"old_department": "PROJECT", "new_department": None}
    service.update_user(session, admin, ids["purchase.user"], now=clock(), is_active=False)
    service.update_user(session, admin, ids["purchase.user"], now=clock(), is_active=True)
    assert [e.event_type for e in events(session)][-2:] == ["user_deactivated", "user_activated"]
    assert session.get(User, ids["purchase.user"]).token_version == before + 4


def test_role_changes_need_a_valid_role_department_combination(env):
    session, clock, ids = env
    admin = principal(session, clock)
    with pytest.raises(ValidationFailed):
        service.update_user(session, admin, ids["mgr.one"], now=clock(), role="department_user")   # no department given
    service.update_user(session, admin, ids["mgr.one"], now=clock(), role="department_user", department="QUALITY")
    with pytest.raises(ValidationFailed):
        service.update_user(session, admin, ids["quality.user"], now=clock(), department=None)
    with pytest.raises(ValidationFailed):
        service.update_user(session, admin, ids["quality.user"], now=clock(), role="administrator", department="QUALITY")
    for bad in ("root", None, 5):
        with pytest.raises(ValidationFailed):
            service.update_user(session, admin, ids["quality.user"], now=clock(), role=bad)
    with pytest.raises(ValidationFailed):
        service.update_user(session, admin, ids["quality.user"], now=clock(), is_active="yes")


def test_password_reset_unlocks_audits_without_the_password_and_changes_the_hash(env):
    session, clock, ids = env
    admin = principal(session, clock)
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(AuthenticationFailed):
            login(session, clock, pw="wrong-password-1")
    old = session.get(User, ids["purchase.user"]).password_hash
    service.update_user(session, admin, ids["purchase.user"], now=clock(), password="Fresh-Password-Value-8")
    u = session.get(User, ids["purchase.user"])
    assert u.password_hash != old and u.locked_until is None and u.failed_login_count == 0
    assert login(session, clock, pw="Fresh-Password-Value-8").access_token
    assert events(session, "password_reset")[-1].detail is None
    with pytest.raises(ValidationFailed):
        service.update_user(session, admin, ids["purchase.user"], now=clock(), password="short")


def test_email_updates_clear_and_conflicts(env):
    session, clock, ids = env
    admin = principal(session, clock)
    service.update_user(session, admin, ids["purchase.user"], now=clock(), email="P@Example.com")
    assert session.get(User, ids["purchase.user"]).email == "p@example.com"
    assert events(session, "user_updated")[-1].detail == {"fields": ["email"]}
    with pytest.raises(Conflict):
        service.update_user(session, admin, ids["quality.user"], now=clock(), email="p@example.com")
    service.update_user(session, admin, ids["purchase.user"], now=clock(), email=None)
    assert session.get(User, ids["purchase.user"]).email is None
    with pytest.raises(ValidationFailed):
        service.update_user(session, admin, ids["purchase.user"], now=clock(), email="not-an-email")


def test_an_update_that_changes_nothing_writes_nothing(env):
    session, clock, ids = env
    admin = principal(session, clock)
    count = len(events(session))
    service.update_user(session, admin, ids["quality.user"], now=clock(), is_active=True, role="department_user")
    assert len(events(session)) == count


def test_administrators_cannot_change_their_own_privileges(env):
    session, clock, ids = env
    admin = principal(session, clock)
    for change in ({"role": "management"}, {"department": "QUALITY"}, {"is_active": False}, {"password": "Another-Password-5"}):
        with pytest.raises(PermissionDenied) as e:
            service.update_user(session, admin, ids["admin.one"], now=clock(), **change)
        assert e.value.reason == "self_modification"
    assert session.get(User, ids["admin.one"]).role == "administrator" and session.get(User, ids["admin.one"]).is_active
    service.update_user(session, admin, ids["admin.one"], now=clock(), email="renamed@example.com")   # harmless fields are fine


def test_unknown_user_ids_raise_not_found(env):
    session, clock, _ = env
    with pytest.raises(NotFound):
        service.update_user(session, principal(session, clock), 99999, now=clock(), is_active=False)


def test_listing_is_ordered_and_paginated(env):
    session, clock, ids = env
    admin = principal(session, clock)
    page = service.list_users(session, admin, limit=3, offset=2)
    assert [u.id for u in page] == sorted(ids.values())[2:5]
    assert [d.code for d in service.list_departments(session, admin)] == ["HELPDESK", "MAINTENANCE", "PROJECT", "PURCHASE", "QUALITY"]


def test_access_denied_events_are_recorded(env):
    session, clock, _ = env
    p = principal(session, clock, "purchase.user", USER_PW)
    service.record_denied(session, p, "role", now=clock(), required="administrator")
    row = events(session, "access_denied")[-1]
    assert row.outcome == "denied" and row.actor_user_id == p.user_id and row.detail == {"reason": "role", "required": "administrator"}


# ---- audit hygiene ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("detail", [{"password": "x"}, {"token": "x"}, {"secret": "x"}, {"unknown_key": "x"}, {"reason": "x" * 65},
                                    {"reason": "Bearer abc.def.ghi"}, {"reason": {"nested": 1}}, {"fields": ["ok", "a\nb"]},
                                    {"reason": "eyJhbGciOi$"}, {"new_role": "x" * 100}])
def test_audit_rejects_unsafe_detail(detail):
    with pytest.raises(ValueError):
        audit.clean_detail(detail)


def test_audit_accepts_short_plain_values_only():
    assert audit.clean_detail({"reason": "bad_password", "locked": True, "fields": ["email"]}) == {"reason": "bad_password", "locked": True, "fields": ["email"]}
    assert audit.clean_detail(None) is None and audit.clean_detail({}) is None
    with pytest.raises(ValueError):
        audit.record(None, "x", "maybe", now=T0)


def test_no_audit_row_contains_any_password_hash_or_token_after_a_busy_session(env):
    session, clock, ids = env
    secrets_used = [ADMIN_PW, USER_PW, "wrong-password-1", "Fresh-Password-Value-8", "New-User-Password-4"]
    admin_login = login(session, clock, "admin.one", ADMIN_PW)
    admin = service.resolve_principal(session, secret=JWT_SECRET, token=admin_login.access_token, now=clock())
    with pytest.raises(AuthenticationFailed):
        login(session, clock, pw="wrong-password-1")
    create(session, clock, admin)
    service.update_user(session, admin, ids["purchase.user"], now=clock(), password="Fresh-Password-Value-8", role="management")
    service.logout(session, admin, now=clock())
    dump = json.dumps([[r.event_type, r.outcome, r.actor_user_id, r.target_user_id, r.detail] for r in events(session)])
    hashes = [u.password_hash for u in session.scalars(select(User))]
    for needle in secrets_used + hashes + [admin_login.access_token, JWT_SECRET, "argon2", "eyJ"]:
        assert needle not in dump
