"""ApiClient behaviour: mocked transports (error handling) and the real backend app (end to end). No sockets."""
import json

import httpx
import pytest

from desktop.api import errors, models
from desktop.api.client import ApiClient, make_http_client
from desktop.config import BackendUrlError
from tests.desktop.conftest import BASE, mock_client

TOKEN = "SECRET.TOKEN.VALUE"
USER_JSON = {"id": 1, "username": "admin.one", "email": None, "role": "administrator", "department": None, "is_active": True,
             "locked": False, "last_login_at": None, "created_at": "2026-12-14T10:00:00Z", "updated_at": "2026-12-14T10:00:00Z"}


def api_with(handler):
    return ApiClient(BASE, http_client=mock_client(handler))


def signed_in(handler):
    seen = []

    def wrapped(request):
        seen.append(request)
        if request.url.path == "/auth/login":
            return httpx.Response(200, json={"access_token": TOKEN, "token_type": "bearer", "expires_in": 900})
        return handler(request)

    client = api_with(wrapped)
    client.login("admin.one", "Some-Password-1")
    return client, seen


# ---- construction / transport safety ---------------------------------------------------------------------------------------
def test_non_loopback_base_urls_are_refused():
    for url in ("http://example.com", "http://10.1.2.3:8000", "http://127.0.0.1.evil.com", "http://user:pw@127.0.0.1"):
        with pytest.raises(BackendUrlError):
            ApiClient(url)


def test_default_http_client_ignores_proxies_cookies_and_redirects(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.invalid:3128")
    client = make_http_client()
    assert client.follow_redirects is False and getattr(client, "_trust_env") is False
    assert client.timeout.connect is not None and client.timeout.read is not None
    client.close()


def test_redirects_are_not_followed():
    api = api_with(lambda r: httpx.Response(302, headers={"Location": "http://evil.example/steal"}))
    with pytest.raises(errors.LoginFailed if False else errors.UnexpectedResponse):
        api._request("GET", "/health", auth=False)


def test_requests_only_ever_go_to_the_loopback_host():
    hosts = []
    api, seen = signed_in(lambda r: httpx.Response(200, json=[]))
    api.list_departments()
    assert {r.url.host for r in seen} == {"127.0.0.1"}


def test_repr_and_str_never_show_the_token():
    api, _ = signed_in(lambda r: httpx.Response(200, json=[]))
    assert TOKEN not in repr(api) and TOKEN not in str(api) and "signed_in=True" in repr(api)


# ---- login -----------------------------------------------------------------------------------------------------------------
def test_login_sends_only_username_and_password_and_keeps_the_token_in_memory_only():
    api, seen = signed_in(lambda r: httpx.Response(200, json=[]))
    body = json.loads(seen[0].content)
    assert seen[0].method == "POST" and seen[0].url.path == "/auth/login" and set(body) == {"username", "password"}
    assert "authorization" not in seen[0].headers and api.is_authenticated
    assert not any(TOKEN in v for v in vars(api).values() if isinstance(v, str) and v is not api._token)


def test_login_returns_the_lifetime_but_not_the_token():
    api = api_with(lambda r: httpx.Response(200, json={"access_token": TOKEN, "token_type": "bearer", "expires_in": 900}))
    assert api.login("a.b.c", "x" * 14) == 900


@pytest.mark.parametrize("status,exc", [(401, errors.LoginFailed), (422, errors.RejectedRequest), (503, errors.ServiceUnavailable),
                                        (403, errors.PermissionDenied), (500, errors.UnexpectedResponse), (404, errors.UnexpectedResponse)])
def test_login_status_codes_map_to_safe_errors(status, exc):
    api = api_with(lambda r: httpx.Response(status, json={"detail": "SERVER-SECRET-DETAIL " + TOKEN}))
    with pytest.raises(exc) as e:
        api.login("admin.one", "Some-Password-1")
    assert "SERVER-SECRET" not in str(e.value) and TOKEN not in str(e.value) and "Some-Password-1" not in str(e.value)
    assert not api.is_authenticated


@pytest.mark.parametrize("payload", [{}, {"access_token": ""}, {"access_token": 5, "expires_in": 900}, {"access_token": "t", "expires_in": "900"},
                                     {"access_token": "t", "expires_in": True}, {"access_token": "t", "token_type": "mac", "expires_in": 9},
                                     [], "text", None])
def test_malformed_login_responses_are_rejected(payload):
    api = api_with(lambda r: httpx.Response(200, json=payload))
    with pytest.raises(errors.UnexpectedResponse):
        api.login("admin.one", "Some-Password-1")
    assert not api.is_authenticated


def test_non_json_and_oversized_responses_are_rejected():
    for response in (httpx.Response(200, content=b"<html>"), httpx.Response(200, content=b"[" + b"1," * 1_100_000 + b"1]")):
        api = api_with(lambda r, resp=response: resp)
        with pytest.raises(errors.UnexpectedResponse):
            api.login("admin.one", "Some-Password-1")


@pytest.mark.parametrize("exc", [httpx.ConnectError("x"), httpx.ConnectTimeout("x"), httpx.ReadTimeout("x"), httpx.RemoteProtocolError("x"),
                                 httpx.WriteError("x")])
def test_network_problems_become_connection_failed(exc):
    def handler(request):
        raise exc
    with pytest.raises(errors.ConnectionFailed) as e:
        api_with(handler).login("admin.one", "Some-Password-1")
    assert "Some-Password-1" not in str(e.value)


def test_empty_credentials_never_reach_the_network():
    api = api_with(lambda r: pytest.fail("no request expected"))
    for u, p in (("", "x"), ("  ", "x"), ("u", ""), (None, "x"), ("u", None), (5, 5)):
        with pytest.raises(errors.LoginFailed):
            api.login(u, p)


def test_a_new_login_attempt_forgets_the_previous_token_first():
    state = {"ok": True}

    def handler(request):
        if state["ok"]:
            return httpx.Response(200, json={"access_token": TOKEN, "token_type": "bearer", "expires_in": 900})
        return httpx.Response(401, json={"detail": "x"})

    api = api_with(handler)
    api.login("admin.one", "Some-Password-1")
    state["ok"] = False
    with pytest.raises(errors.LoginFailed):
        api.login("admin.one", "bad")
    assert not api.is_authenticated


# ---- authenticated calls ---------------------------------------------------------------------------------------------------
def test_bearer_token_is_sent_on_authenticated_calls_only():
    api, seen = signed_in(lambda r: httpx.Response(200, json=[]))
    api.list_departments()
    assert seen[-1].headers["authorization"] == "Bearer " + TOKEN and "Bearer" not in str(seen[-1].url)


def test_calls_without_a_token_fail_locally_without_a_request():
    api = api_with(lambda r: pytest.fail("no request expected"))
    for call in (api.get_current_user, api.list_departments, lambda: api.list_users(limit=5)):
        with pytest.raises(errors.NotAuthenticated):
            call()


def test_401_on_an_authenticated_call_means_session_expired_and_forgets_the_token():
    api, _ = signed_in(lambda r: httpx.Response(401, json={"detail": "Not authenticated"}))
    with pytest.raises(errors.SessionExpired):
        api.get_current_user()
    assert not api.is_authenticated


@pytest.mark.parametrize("status,exc", [(403, errors.PermissionDenied), (422, errors.RejectedRequest), (503, errors.ServiceUnavailable),
                                        (500, errors.UnexpectedResponse)])
def test_status_codes_on_authenticated_calls(status, exc):
    api, _ = signed_in(lambda r: httpx.Response(status, json={"detail": "SERVER-SECRET"}))
    with pytest.raises(exc) as e:
        api.list_users()
    assert "SERVER-SECRET" not in e.value.message and TOKEN not in e.value.message
    if status != 401:
        assert api.is_authenticated                         # only a 401 ends the session


def test_current_user_is_parsed_and_validated():
    api, _ = signed_in(lambda r: httpx.Response(200, json=USER_JSON))
    user = api.get_current_user()
    assert (user.username, user.role, user.department, user.role_label, user.department_label) == ("admin.one", "administrator", None, "Administrator", "None")
    for broken in ({**USER_JSON, "id": "1"}, {**USER_JSON, "id": True}, {k: v for k, v in USER_JSON.items() if k != "role"},
                   {**USER_JSON, "is_active": "yes"}, [USER_JSON]):
        api2, _ = signed_in(lambda r, b=broken: httpx.Response(200, json=b))
        with pytest.raises(errors.UnexpectedResponse):
            api2.get_current_user()


def test_list_users_parameters_and_parsing():
    api, seen = signed_in(lambda r: httpx.Response(200, json=[USER_JSON]))
    rows = api.list_users(limit=10, offset=20)
    assert seen[-1].url.params["limit"] == "10" and seen[-1].url.params["offset"] == "20" and rows[0].username == "admin.one"
    for limit, offset in ((0, 0), (201, 0), (10, -1), ("5", 0), (True, 0), (5, "x")):
        with pytest.raises(errors.RejectedRequest):
            api.list_users(limit=limit, offset=offset)


def test_list_departments_parsing_and_bad_shapes():
    api, _ = signed_in(lambda r: httpx.Response(200, json=[{"code": "QUALITY", "name": "Quality"}]))
    assert api.list_departments() == [models.DepartmentRow("QUALITY", "Quality")]
    for bad in ({"code": "Q"}, "x", [1], [{"code": 5, "name": "x"}], {"code": "Q", "name": "Q"}):
        api2, _ = signed_in(lambda r, b=bad: httpx.Response(200, json=b))
        with pytest.raises(errors.UnexpectedResponse):
            api2.list_departments()


# ---- logout ----------------------------------------------------------------------------------------------------------------
def test_logout_posts_with_the_token_and_forgets_it():
    api, seen = signed_in(lambda r: httpx.Response(204))
    api.logout()
    assert seen[-1].method == "POST" and seen[-1].url.path == "/auth/logout" and seen[-1].headers["authorization"].startswith("Bearer ")
    assert not api.is_authenticated


@pytest.mark.parametrize("response", [httpx.Response(401, json={}), httpx.Response(503, json={}), httpx.Response(500)])
def test_logout_forgets_the_token_even_when_the_server_refuses(response):
    api, _ = signed_in(lambda r: response)
    with pytest.raises(errors.ApiError):
        api.logout()
    assert not api.is_authenticated


def test_logout_when_the_backend_is_down_still_forgets_the_token():
    def handler(request):
        if request.url.path == "/auth/login":
            return httpx.Response(200, json={"access_token": TOKEN, "token_type": "bearer", "expires_in": 900})
        raise httpx.ConnectError("down")
    api = api_with(handler)
    api.login("admin.one", "Some-Password-1")
    with pytest.raises(errors.ConnectionFailed):
        api.logout()
    assert not api.is_authenticated
    api.logout()                                            # signed out already: no request, no error


# ---- end to end against the real backend application ---------------------------------------------------------------------------
def real(backend):
    return ApiClient(BASE, http_client=backend.client)


def test_real_backend_administrator_flow(backend, creds):
    api = real(backend)
    assert api.login(*creds["admin"]) == 900
    me = api.get_current_user()
    assert (me.username, me.role, me.department) == ("admin.one", "administrator", None)
    users = api.list_users(limit=200)
    assert len(users) == 7 and {u.username for u in users} >= {"admin.one", "mgr.one", "quality.user"}
    assert [d.code for d in api.list_departments()] == ["HELPDESK", "MAINTENANCE", "PROJECT", "PURCHASE", "QUALITY"]
    token = api._token
    api.logout()
    assert not api.is_authenticated
    assert backend.client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401      # revoked server-side


def test_real_backend_wrong_password_unknown_user_and_lockout_look_the_same(backend):
    api = real(backend)
    for name, pw in (("admin.one", "Wrong-Password-123"), ("ghost.user", "Wrong-Password-123")):
        with pytest.raises(errors.LoginFailed) as e:
            api.login(name, pw)
        assert e.value.message == errors.LoginFailed.default_message
    for _ in range(5):
        with pytest.raises(errors.LoginFailed):
            api.login("quality.user", "Wrong-Password-123")
    with pytest.raises(errors.LoginFailed):
        api.login("quality.user", "User-Password-Correct-3")


@pytest.mark.parametrize("who", ["management", "purchase"])
def test_real_backend_non_administrators_get_permission_denied_on_admin_calls(backend, creds, who):
    api = real(backend)
    api.login(*creds[who])
    assert api.get_current_user().role in ("management", "department_user")
    for call in (api.list_users, api.list_departments):
        with pytest.raises(errors.PermissionDenied):
            call()
    assert api.is_authenticated                                  # a 403 does not end the session


def test_real_backend_revoked_session_raises_session_expired(backend, creds):
    api = real(backend)
    api.login(*creds["admin"])
    backend.client.post("/auth/logout", headers={"Authorization": f"Bearer {api._token}"})
    with pytest.raises(errors.SessionExpired):
        api.list_users()
    assert not api.is_authenticated


def test_real_backend_expired_token_raises_session_expired(backend, creds):
    api = real(backend)
    api.login(*creds["admin"])
    backend.clock.advance(minutes=16)
    with pytest.raises(errors.SessionExpired):
        api.get_current_user()


def test_real_backend_database_outage_is_a_safe_503():
    from tests.auth_support import Env

    def boom(url):
        raise RuntimeError("password=hunter2 host=secret-db")
    env = Env(engine_factory=boom)
    api = ApiClient(BASE, http_client=env.client)
    with pytest.raises(errors.ServiceUnavailable) as e:
        api.login("admin.one", "Admin-Password-Correct-1")
    assert "hunter2" not in e.value.message and "secret-db" not in e.value.message


# ---- Stage 3: purchase sync status -----------------------------------------------------------------------------------------------
SYNC_JSON = {"state": "failed", "stale_after_seconds": 3600,
             "latest_attempt": {"status": "failed", "mode": "full", "started_at": "2026-12-15T08:00:00Z",
                                "finished_at": "2026-12-15T08:05:00Z", "records_seen": 40, "error_code": "database_error"},
             "last_success": {"mode": "full", "started_at": "2026-12-14T10:10:00Z", "finished_at": "2026-12-14T10:15:00Z",
                              "records_seen": 20308}}


def test_get_purchase_sync_status_is_one_get_and_is_parsed():
    client, seen = signed_in(lambda request: httpx.Response(200, json=SYNC_JSON))
    status = client.get_purchase_sync_status()
    sent = [r for r in seen if r.url.path != "/auth/login"]
    assert [(r.method, r.url.path) for r in sent] == [("GET", "/purchases/sync-status")] and not sent[0].url.params
    assert status.state == "failed" and status.latest_attempt.error_code == "database_error" and status.last_success.records_seen == 20308


def test_get_purchase_sync_status_rejects_a_malformed_body_and_maps_errors():
    client, _ = signed_in(lambda request: httpx.Response(200, json={"state": "exploded"}))
    with pytest.raises(errors.UnexpectedResponse):
        client.get_purchase_sync_status()
    client, _ = signed_in(lambda request: httpx.Response(403, json={"detail": "Forbidden"}))
    with pytest.raises(errors.PermissionDenied):
        client.get_purchase_sync_status()
    client, _ = signed_in(lambda request: httpx.Response(401, json={"detail": "x"}))
    with pytest.raises(errors.SessionExpired):
        client.get_purchase_sync_status()


def test_real_backend_purchase_sync_status_for_a_purchase_user_with_no_history(backend, creds):
    api = real(backend)
    api.login(*creds["purchase"])
    status = api.get_purchase_sync_status()
    assert status.state == "never_synced" and status.latest_attempt is None and status.last_success is None
    assert status.stale_after_seconds == 3600
