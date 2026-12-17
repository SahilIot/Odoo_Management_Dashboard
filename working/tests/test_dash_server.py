"""Separate application assembly (app/server.py). app/main.py and its no-routes test stay unchanged."""
import sys
import types

import pytest
from fastapi.testclient import TestClient

from app.config import ConfigError
from app.core.settings import DashboardSettings, load_dashboard_settings
from app.main import app as stub_app
from app import server

SECRET = "x" * 8 + "abcdefghijklmnopqrstuvwxyz0123456789"


def settings(**extra):
    env = {"DASHBOARD_JWT_SECRET": SECRET, **extra}
    return load_dashboard_settings(env)


def paths(app):
    """API paths as OpenAPI describes them (independent of how the framework stores included routers)."""
    return set(app.openapi()["paths"])


def stub_paths(app):
    return {r.path for r in app.routes}


def test_main_stub_is_unchanged_and_still_has_no_business_routes():
    assert stub_paths(stub_app) <= {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}


BUSINESS_FREE_ROUTES = {"/health", "/health/ready", "/auth/login", "/auth/logout", "/auth/me", "/admin/users",
                        "/admin/users/{user_id}", "/admin/departments"}
# Stage B: read-only Purchase dashboard (GET only; see tests/test_purchase_api.py)
PURCHASE_ROUTES = {"/purchases", "/purchases/summary", "/purchases/status-distribution", "/purchases/options",
                   "/purchases/sync-status", "/purchases/{order_id}"}
# Stage 6A: read-only Purchase Intelligence (GET only; see tests/test_purchase_intelligence.py)
PURCHASE_ROUTES |= {"/purchases/intelligence/overview", "/purchases/intelligence/late", "/purchases/intelligence/suppliers",
                    "/purchases/intelligence/follow-up"}
# Stage 7B.3: which buyers have orders needing follow-up (GET only; see tests/test_purchase_follow_up_people.py)
PURCHASE_ROUTES |= {"/purchases/intelligence/follow-up/people"}
# Stage 7B.1c: estimated approval / RFQ ageing (GET only; see tests/test_purchase_attention.py)
PURCHASE_ROUTES |= {"/purchases/intelligence/attention"}
# Delayed Goods Receipts (GET only; see tests/test_purchase_receipts.py)
PURCHASE_ROUTES |= {"/purchases/receipts", "/purchases/receipts/summary", "/purchases/receipts/options", "/purchases/receipts/{receipt_id}",
                    "/purchases/receipts/nem-delayed"}


def test_server_app_has_only_health_auth_admin_purchase_routes_plus_docs_in_development():
    app = server.create_app(settings())
    assert paths(app) == BUSINESS_FREE_ROUTES | PURCHASE_ROUTES
    c = TestClient(app)
    assert c.get("/docs").status_code == 200 and c.get("/openapi.json").status_code == 200


def test_production_disables_docs():
    url = "postgresql+psycopg://u:p@db.company.example/d?sslmode=verify-full"
    app = server.create_app(settings(DASHBOARD_ENV="production", DASHBOARD_PROD_DATABASE_URL=url))
    assert paths(app) == BUSINESS_FREE_ROUTES | PURCHASE_ROUTES
    c = TestClient(app)
    assert all(c.get(p).status_code == 404 for p in ("/docs", "/redoc", "/openapi.json"))


def test_health_returns_status_only_and_needs_no_database_or_odoo(no_network):
    r = TestClient(server.create_app(settings())).get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"} and no_network == []


def test_only_get_is_allowed_on_health():
    c = TestClient(server.create_app(settings()))
    for m in ("post", "put", "delete", "patch"):
        assert getattr(c, m)("/health").status_code == 405


def test_settings_are_attached_without_leaking_secrets_in_responses():
    app = server.create_app(settings())
    assert app.state.settings.jwt_secret == SECRET
    assert SECRET not in TestClient(app).get("/openapi.json").text


def test_server_module_uses_only_the_existing_database_layer_and_nothing_else():
    code = open(server.__file__).read()
    for banned in ("app.sync", "app.odoo", "xmlrpc", "os.environ", "getenv", "create_engine", "sqlite", "print(", "logging"):
        assert banned not in code
    assert "from app.db.session import make_engine" in code


def test_serve_binds_loopback_only(monkeypatch):
    calls = []
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(
        run=lambda app, host, port, **kw: calls.append((host, port, kw))))
    server.serve(settings(DASHBOARD_PORT="8123"))
    assert [c[:2] for c in calls] == [("127.0.0.1", 8123)]
    assert calls[0][2]["access_log"] is False
    from app.core.log import uvicorn_log_config
    assert calls[0][2]["log_config"] == uvicorn_log_config()    # uvicorn's own access line is off


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.5", "::", "localhost", ""])
def test_serve_refuses_any_other_bind_address(monkeypatch, host):
    calls = []
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=lambda *a, **k: calls.append(1)))
    s = DashboardSettings(environment="development", jwt_secret=SECRET, bind_host=host, port=8000, database_url=None)
    with pytest.raises(ConfigError):
        server.serve(s)
    assert calls == []
