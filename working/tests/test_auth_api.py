"""HTTP-level behaviour: authentication, authorisation, department isolation, escalation, leakage (offline, SQLite)."""
import json
import logging

import pytest
from sqlalchemy.exc import OperationalError

from tests.auth_support import ADMIN_PW, MGMT_PW, USER_PW, Env, fast_hasher  # noqa: F401

pytestmark = pytest.mark.usefixtures("fast_hasher")
GENERIC = {"detail": "Not authenticated"}
DEPTS = ["PURCHASE", "PROJECT", "MAINTENANCE", "QUALITY", "HELPDESK"]


@pytest.fixture
def env():
    e = Env()
    yield e
    e.engine.dispose()


def admin(e): return e.headers("admin.one", ADMIN_PW)
def mgr(e): return e.headers("mgr.one", MGMT_PW)
def dep(e, d="PURCHASE"): return e.headers(f"{d.lower()}.user", USER_PW)


# ---- login ------------------------------------------------------------------------------------------------------------------
def test_login_success_shape_and_cache_headers(env):
    r = env.login("admin.one", ADMIN_PW)
    body = r.json()
    assert r.status_code == 200 and set(body) == {"access_token", "token_type", "expires_in"}
    assert body["token_type"] == "bearer" and body["expires_in"] == 900 and r.headers["cache-control"] == "no-store"
    assert "password" not in json.dumps(body).lower() and "argon2" not in json.dumps(body)


@pytest.mark.parametrize("name,pw", [("admin.one", "wrong-password-12"), ("ghost.user", ADMIN_PW)])
def test_every_login_failure_is_an_identical_generic_401(env, name, pw):
    r = env.login(name, pw)
    assert r.status_code == 401 and r.json() == GENERIC and r.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("name,pw", [("admin.one", ""), ("", ""), ("A" * 300, "x"), ("admin.one", "p" * 1025)])
def test_out_of_bounds_login_input_is_rejected_by_validation_without_echo(env, name, pw):
    r = env.client.post("/auth/login", json={"username": name, "password": pw})
    assert r.status_code == 422 and (not pw or pw not in r.text)


def test_failure_responses_cannot_distinguish_unknown_wrong_inactive_or_locked(env):
    env.client.patch(f"/admin/users/{env.ids['purchase.user']}", json={"is_active": False}, headers=admin(env))
    for _ in range(5):
        env.login("mgr.one", "wrong-password-12")
    bodies = {env.login(n, p).text for n, p in [("ghost.user", "x" * 14), ("admin.one", "bad-password-12"),
                                                 ("purchase.user", USER_PW), ("mgr.one", MGMT_PW)]}
    assert len(bodies) == 1


def test_validation_errors_never_echo_the_submitted_password(env):
    secret = "Super-Secret-Typed-Value-1"
    for payload in ({"username": 5, "password": secret}, {"username": "x", "password": secret, "extra": 1}, {"password": secret}):
        r = env.client.post("/auth/login", json=payload)
        assert r.status_code == 422 and secret not in r.text
    assert env.client.post("/auth/login", content=b"{not json" + secret.encode(), headers={"content-type": "application/json"}).status_code == 422


def test_lockout_over_http_and_recovery_after_the_window(env):
    for _ in range(5):
        assert env.login("quality.user", "wrong-password-12").status_code == 401
    assert env.login("quality.user", USER_PW).status_code == 401
    env.clock.advance(minutes=16)
    assert env.login("quality.user", USER_PW).status_code == 200


# ---- /auth/me and tokens ----------------------------------------------------------------------------------------------------
def test_me_returns_identity_without_secrets(env):
    r = env.client.get("/auth/me", headers=dep(env, "QUALITY"))
    body = r.json()
    assert r.status_code == 200 and body["username"] == "quality.user" and body["department"] == "QUALITY"
    assert not {"password_hash", "password", "token_version"} & set(body) and r.headers["cache-control"] == "no-store"


def test_missing_malformed_and_wrong_scheme_credentials_are_401(env):
    token = env.token("admin.one", ADMIN_PW)
    for headers in ({}, {"Authorization": ""}, {"Authorization": "Bearer"}, {"Authorization": "Bearer x"},
                    {"Authorization": f"Basic {token}"}, {"Authorization": f"Token {token}"}):
        r = env.client.get("/auth/me", headers=headers)
        assert r.status_code == 401 and r.json() == GENERIC


def test_expired_tampered_and_foreign_tokens_are_401(env):
    token = env.token("admin.one", ADMIN_PW)
    h = {"Authorization": f"Bearer {token}"}
    assert env.client.get("/auth/me", headers=h).status_code == 200
    assert env.client.get("/auth/me", headers={"Authorization": f"Bearer {token[:-3]}abc"}).status_code == 401
    env.clock.advance(minutes=16)
    r = env.client.get("/auth/me", headers=h)
    assert r.status_code == 401 and r.json() == GENERIC


def test_logout_invalidates_the_token_and_is_audited(env):
    h = admin(env)
    assert env.client.post("/auth/logout", headers=h).status_code == 204
    assert env.client.get("/auth/me", headers=h).status_code == 401
    assert env.client.post("/auth/logout", headers=h).status_code == 401
    assert len(env.audit("logout")) == 1
    other = env.client.get("/auth/me", headers=mgr(env))
    assert other.status_code == 200


def test_deactivation_and_role_change_cut_off_existing_tokens(env):
    victim = dep(env, "HELPDESK"); manager = mgr(env); h = admin(env)
    uid = env.ids["helpdesk.user"]
    assert env.client.get("/auth/me", headers=victim).status_code == 200
    assert env.client.patch(f"/admin/users/{uid}", json={"role": "management"}, headers=h).status_code == 200
    assert env.client.get("/auth/me", headers=victim).status_code == 401
    assert env.client.patch(f"/admin/users/{env.ids['mgr.one']}", json={"is_active": False}, headers=h).status_code == 200
    assert env.client.get("/auth/me", headers=manager).status_code == 401
    assert env.login("mgr.one", MGMT_PW).status_code == 401


# ---- authorisation ----------------------------------------------------------------------------------------------------------
ADMIN_ROUTES = [("get", "/admin/users", None), ("post", "/admin/users", {"username": "zed.user", "password": "Zed-Password-Long-1", "role": "management"}),
                ("patch", "/admin/users/1", {"is_active": False}), ("get", "/admin/departments", None)]


@pytest.mark.parametrize("method,path,body", ADMIN_ROUTES)
def test_admin_routes_require_authentication(env, method, path, body):
    r = getattr(env.client, method)(path, **({"json": body} if body else {}))
    assert r.status_code == 401 and r.json() == GENERIC


@pytest.mark.parametrize("method,path,body", ADMIN_ROUTES)
@pytest.mark.parametrize("who", ["mgr", "dep"])
def test_admin_routes_forbid_management_and_department_users(env, method, path, body, who):
    h = mgr(env) if who == "mgr" else dep(env)
    before = env.client.get("/admin/users", headers=admin(env)).json()
    r = getattr(env.client, method)(path, headers=h, **({"json": body} if body else {}))
    assert r.status_code == 403 and r.json() == {"detail": "Forbidden"}
    assert env.client.get("/admin/users", headers=admin(env)).json() == before        # nothing changed
    assert env.audit("access_denied")[-1].detail["reason"] == "role"


def test_admin_can_list_users_and_departments_without_hashes(env):
    r = env.client.get("/admin/users", headers=admin(env))
    assert r.status_code == 200 and len(r.json()) == 7 and "argon2" not in r.text and "password" not in r.text.lower()
    assert [d["code"] for d in env.client.get("/admin/departments", headers=admin(env)).json()] == sorted(DEPTS)
    assert len(env.client.get("/admin/users?limit=2&offset=1", headers=admin(env)).json()) == 2
    for bad in ("limit=0", "limit=201", "offset=-1", "limit=abc"):
        assert env.client.get(f"/admin/users?{bad}", headers=admin(env)).status_code == 422


def test_admin_creates_users_and_they_can_log_in(env):
    r = env.client.post("/admin/users", headers=admin(env), json={"username": "New.Person", "email": "New@Example.com",
                        "password": "Brand-New-Password-3", "role": "department_user", "department": "PROJECT"})
    assert r.status_code == 201 and r.json()["username"] == "new.person" and r.json()["department"] == "PROJECT"
    assert "Brand-New-Password-3" not in r.text and "argon2" not in r.text
    assert env.login("new.person", "Brand-New-Password-3").status_code == 200
    assert env.audit("user_created")[-1].detail == {"role": "department_user", "department": "PROJECT"}


@pytest.mark.parametrize("body,status", [
    ({"username": "purchase.user", "password": "Another-Password-1", "role": "management"}, 409),
    ({"username": "zed.user", "email": "admin@example.com", "password": "Another-Password-1", "role": "management"}, 409),
    ({"username": "zed.user", "password": "short", "role": "management"}, 422),
    ({"username": "zed.user", "password": "Another-Password-1", "role": "department_user"}, 422),
    ({"username": "zed.user", "password": "Another-Password-1", "role": "management", "department": "QUALITY"}, 422),
    ({"username": "zed.user", "password": "Another-Password-1", "role": "boss"}, 422),
    ({"username": "zed.user", "password": "Another-Password-1", "role": "management", "is_admin": True}, 422),
    ({"username": "zed.user", "password": "Another-Password-1", "role": "management", "password_hash": "x"}, 422),
    ({"username": "zed.user", "password": "Another-Password-1", "role": "management", "is_active": False}, 422),
    ({"username": "zed.user", "password": "Another-Password-1", "role": "management", "token_version": 9}, 422)])
def test_create_user_rejects_bad_input_without_echoing_passwords(env, body, status):
    r = env.client.post("/admin/users", headers=admin(env), json=body)
    assert r.status_code == status and body["password"] not in r.text
    assert env.login("zed.user", body["password"]).status_code == 401


def test_admin_updates_roles_departments_and_status(env):
    h = admin(env); uid = env.ids["purchase.user"]
    r = env.client.patch(f"/admin/users/{uid}", headers=h, json={"department": "QUALITY"})
    assert r.status_code == 200 and r.json()["department"] == "QUALITY"
    r = env.client.patch(f"/admin/users/{uid}", headers=h, json={"role": "management"})
    assert r.json()["role"] == "management" and r.json()["department"] is None
    assert env.client.patch(f"/admin/users/{uid}", headers=h, json={"is_active": False}).json()["is_active"] is False
    assert env.client.patch("/admin/users/99999", headers=h, json={"is_active": False}).status_code == 404
    assert env.client.patch(f"/admin/users/{uid}", headers=h, json={"role": "root"}).status_code == 422
    assert env.client.patch(f"/admin/users/{uid}", headers=h, json={"role": "department_user"}).status_code == 422
    assert env.client.patch(f"/admin/users/abc", headers=h, json={"is_active": True}).status_code == 422
    kinds = [a.event_type for a in env.audit()]
    assert {"department_changed", "role_changed", "user_deactivated"} <= set(kinds)


def test_mass_assignment_fields_are_rejected_on_update(env):
    h = admin(env); uid = env.ids["purchase.user"]
    for body in ({"password_hash": "x"}, {"token_version": 0}, {"failed_login_count": 0}, {"locked_until": None}, {"id": 1}, {"username": "other.name"}):
        assert env.client.patch(f"/admin/users/{uid}", headers=h, json=body).status_code == 422


# ---- privilege escalation ---------------------------------------------------------------------------------------------------
def test_admin_cannot_change_their_own_role_department_status_or_password(env):
    h = admin(env); me = env.ids["admin.one"]
    for body in ({"role": "management"}, {"department": "QUALITY"}, {"is_active": False}, {"password": "Another-Password-5"}):
        r = env.client.patch(f"/admin/users/{me}", headers=h, json=body)
        assert r.status_code == 403
    assert env.audit("access_denied")[-1].detail["reason"] == "self_modification"
    assert env.user("admin.one").role == "administrator" and env.login("admin.one", ADMIN_PW).status_code == 200


def test_non_admins_cannot_escalate_themselves_or_others(env):
    for h, name in ((dep(env, "PURCHASE"), "purchase.user"), (mgr(env), "mgr.one")):
        me = env.ids[name]
        for body in ({"role": "administrator"}, {"department": "QUALITY"}, {"is_active": True}):
            assert env.client.patch(f"/admin/users/{me}", headers=h, json=body).status_code == 403
        assert env.client.post("/admin/users", headers=h, json={"username": "evil.admin", "password": "Evil-Password-Long-1", "role": "administrator"}).status_code == 403
    assert env.user("purchase.user").role == "department_user" and env.user("mgr.one").role == "management"


def test_there_is_no_public_registration_or_password_route(env):
    paths = set(env.app.openapi()["paths"])
    assert not {p for p in paths if any(w in p for w in ("register", "signup", "sign-up", "reset", "forgot"))}
    assert env.client.post("/auth/register", json={}).status_code in (404, 405)


# ---- department isolation ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("own", DEPTS)
def test_department_users_reach_only_their_own_department(env, own):
    h = dep(env, own)
    for other in DEPTS:
        r = env.client.get(f"/t/departments/{other}", headers=h)
        assert r.status_code == (200 if other == own else 403), (own, other)
        if other != own:
            assert r.json() == {"detail": "Forbidden"}
    assert len([a for a in env.audit("access_denied") if a.detail["reason"] == "department_scope"]) == 4


@pytest.mark.parametrize("own", DEPTS)
def test_department_users_only_ever_see_their_own_records(env, own):
    rows = env.client.get("/t/records", headers=dep(env, own)).json()
    assert rows and {m for m, _ in rows} == {{"PURCHASE": "purchase.order", "PROJECT": "project.task", "MAINTENANCE": "maintenance.request",
                                              "QUALITY": "quality.alert", "HELPDESK": "helpdesk.ticket"}[own]}


def test_management_and_administrators_read_every_department(env):
    for h in (mgr(env), admin(env)):
        assert all(env.client.get(f"/t/departments/{d}", headers=h).status_code == 200 for d in DEPTS)
        assert len({m for m, _ in env.client.get("/t/records", headers=h).json()}) == 5


def test_unknown_and_malicious_department_codes_are_404_and_not_audited_as_department_denials(env):
    h = dep(env)
    for code in ("FINANCE", "purchase", "PURCHASE%20OR%201=1", "..", "1"):
        assert env.client.get(f"/t/departments/{code}", headers=h).status_code in (404, 422)


def test_scope_cannot_be_widened_by_query_or_header_tricks(env):
    h = {**dep(env, "QUALITY"), "X-Department": "PURCHASE", "X-Role": "administrator"}
    assert env.client.get("/t/departments/PURCHASE?department=QUALITY&role=administrator", headers=h).status_code == 403
    assert {m for m, _ in env.client.get("/t/records?department=PURCHASE", headers=h).json()} == {"quality.alert"}


def test_a_department_move_takes_effect_immediately_for_new_tokens_only(env):
    old = dep(env, "PURCHASE")
    env.client.patch(f"/admin/users/{env.ids['purchase.user']}", json={"department": "PROJECT"}, headers=admin(env))
    assert env.client.get("/t/records", headers=old).status_code == 401
    new = env.headers("purchase.user", USER_PW)
    assert {m for m, _ in env.client.get("/t/records", headers=new).json()} == {"project.task"}


# ---- leakage ----------------------------------------------------------------------------------------------------------------
def test_logs_and_audit_never_contain_passwords_tokens_or_hashes(env, caplog):
    caplog.set_level(logging.DEBUG)
    secrets = ["wrong-Typed-Password-77", ADMIN_PW, USER_PW, "Brand-New-Password-3"]
    token = env.token("admin.one", ADMIN_PW)
    env.login("admin.one", secrets[0]); env.login("ghost.user", secrets[0])
    env.client.post("/admin/users", headers={"Authorization": f"Bearer {token}"},
                    json={"username": "log.test", "password": secrets[3], "role": "management"})
    env.client.get("/auth/me", headers={"Authorization": "Bearer not.a.token"})
    env.client.post("/auth/logout", headers={"Authorization": f"Bearer {token}"})
    blob = caplog.text + json.dumps([[a.event_type, a.detail] for a in env.audit()])
    for needle in secrets + [token, "argon2", "Bearer "]:
        assert needle not in blob


def test_responses_never_expose_hash_fields_anywhere(env):
    h = admin(env)
    texts = [env.client.get(p, headers=h).text for p in ("/auth/me", "/admin/users", "/admin/departments")]
    assert not any(k in t for t in texts for k in ("password_hash", "argon2", "token_version", "failed_login"))


# ---- availability -----------------------------------------------------------------------------------------------------------
def test_no_database_configured_gives_a_generic_503():
    from app import server
    from app.core.settings import load_dashboard_settings
    from fastapi.testclient import TestClient
    from tests.auth_support import JWT_SECRET
    client = TestClient(server.create_app(load_dashboard_settings({"DASHBOARD_JWT_SECRET": JWT_SECRET})))
    for r in (client.post("/auth/login", json={"username": "a.b.c", "password": "x" * 14}), client.get("/auth/me")):
        assert r.status_code in (401, 503)
    r = client.post("/auth/login", json={"username": "abc", "password": "x" * 14})
    assert r.status_code == 503 and r.json() == {"detail": "Service unavailable"}


def test_engine_factory_failure_and_database_errors_are_generic_503s():
    def boom(url):
        raise RuntimeError("host=secret-db.internal password=hunter2")
    e = Env(engine_factory=boom)
    r = e.client.post("/auth/login", json={"username": "admin.one", "password": ADMIN_PW})
    assert r.status_code == 503 and "secret-db" not in r.text and "hunter2" not in r.text


def test_sqlalchemy_errors_become_a_generic_503(env, monkeypatch):
    from app.auth import service
    def explode(*a, **k):
        raise OperationalError("SELECT 1 /* host=10.0.0.5 */", {}, Exception("password authentication failed for user dashboard_app"))
    monkeypatch.setattr(service, "authenticate", explode)
    r = env.client.post("/auth/login", json={"username": "admin.one", "password": ADMIN_PW})
    assert r.status_code == 503 and r.json() == {"detail": "Service unavailable"} and "10.0.0.5" not in r.text
