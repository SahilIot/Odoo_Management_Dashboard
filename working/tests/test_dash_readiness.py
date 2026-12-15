"""Readiness / liveness / engine-lifecycle tests. Only in-memory SQLite stand-ins and fakes are used (via
dependency injection, never through settings); no PostgreSQL server and no network is contacted."""
import logging

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import StaticPool

from app import server
from app.core.settings import load_dashboard_settings
from app.db import session as dbsession

SECRET = "x" * 8 + "abcdefghijklmnopqrstuvwxyz0123456789"
PASSWORD = "dbpw-TOPSECRET-77"
URL = f"postgresql+psycopg://dashboard_app:{PASSWORD}@localhost:5432/odoo_dashboard_dev"


def settings(with_db=True):
    env = {"DASHBOARD_JWT_SECRET": SECRET}
    if with_db:
        env["DASHBOARD_DEV_DATABASE_URL"] = URL
    return load_dashboard_settings(env)


class Spy:
    """An engine factory that records use. Returns an in-memory SQLite engine (test double only)."""

    def __init__(self, fail_query=False, fail_create=False):
        self.created, self.urls, self.disposed, self.checkouts, self.checkins = 0, [], 0, 0, 0
        self.fail_query, self.fail_create = fail_query, fail_create

    def __call__(self, url):
        self.urls.append(url)
        if self.fail_create:
            raise RuntimeError(f"cannot create {url}")
        self.created += 1
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        event.listen(engine, "checkout", lambda *a: setattr(self, "checkouts", self.checkouts + 1))
        event.listen(engine, "checkin", lambda *a: setattr(self, "checkins", self.checkins + 1))
        if self.fail_query:
            @event.listens_for(engine, "before_cursor_execute")
            def boom(*a):
                raise OperationalError("SELECT 1", {}, Exception(f"FATAL password authentication failed {PASSWORD} {URL}"))
        real_dispose = engine.dispose
        engine.dispose = lambda *a, **k: (setattr(self, "disposed", self.disposed + 1), real_dispose(*a, **k))[1]
        return engine


def client(spy, with_db=True):
    return TestClient(server.create_app(settings(with_db), engine_factory=spy))


def test_creating_the_app_and_calling_liveness_never_create_an_engine():
    spy = Spy()
    with client(spy) as c:
        assert c.get("/health").json() == {"status": "ok"}
    assert spy.created == 0 and spy.urls == [] and spy.disposed == 0


def test_readiness_creates_the_engine_lazily_once_and_reuses_it():
    spy = Spy()
    with client(spy) as c:
        for _ in range(3):
            r = c.get("/health/ready")
            assert r.status_code == 200 and r.json() == {"status": "ready"}
    assert spy.created == 1 and spy.urls == [URL]


def test_readiness_without_a_configured_database_is_unavailable_and_creates_nothing():
    spy = Spy()
    with client(spy, with_db=False) as c:
        r = c.get("/health/ready")
    assert r.status_code == 503 and r.json() == {"status": "unavailable"} and spy.created == 0


def test_liveness_is_independent_of_the_database_state():
    for kwargs in ({"fail_query": True}, {"fail_create": True}):
        with client(Spy(**kwargs)) as c:
            assert c.get("/health").status_code == 200
    with client(Spy(), with_db=False) as c:
        assert c.get("/health").status_code == 200


@pytest.mark.parametrize("kwargs", [{"fail_query": True}, {"fail_create": True}])
def test_database_failures_give_one_generic_503_with_no_secrets_anywhere(kwargs, caplog):
    caplog.set_level(logging.DEBUG)
    with client(Spy(**kwargs)) as c:
        r = c.get("/health/ready")
    body = r.text + str(dict(r.headers)) + caplog.text
    assert r.status_code == 503 and r.json() == {"status": "unavailable"}
    assert PASSWORD not in body and "dashboard_app" not in body and "odoo_dashboard_dev" not in body and "FATAL" not in body


def test_readiness_recovers_after_a_failure():
    spy = Spy()
    box = {"fail": True}
    real = spy.__call__

    def flaky(url):
        engine = real(url)
        original = engine.connect

        def connect(*a, **k):
            if box["fail"]:
                raise OperationalError("x", {}, Exception("down"))
            return original(*a, **k)
        engine.connect = connect
        return engine

    with TestClient(server.create_app(settings(), engine_factory=flaky)) as c:
        assert c.get("/health/ready").status_code == 503
        box["fail"] = False
        assert c.get("/health/ready").status_code == 200


def test_every_connection_is_returned_to_the_pool_even_when_the_query_fails():
    for kwargs in ({}, {"fail_query": True}):
        spy = Spy(**kwargs)
        with client(spy) as c:
            c.get("/health/ready")
        assert spy.checkouts == spy.checkins


def test_engine_is_disposed_exactly_once_on_shutdown_and_only_if_created():
    spy = Spy()
    with client(spy) as c:
        c.get("/health/ready")
        assert spy.disposed == 0
    assert spy.created == 1 and spy.disposed == 1
    idle = Spy()
    with client(idle):
        pass
    assert idle.disposed == 0


def test_readiness_responses_are_not_cacheable_and_only_accept_get():
    with client(Spy()) as c:
        assert c.get("/health/ready").headers["cache-control"] == "no-store"
        assert c.get("/health/ready").headers["cache-control"] == "no-store"
        for m in ("post", "put", "delete", "patch"):
            assert getattr(c, m)("/health/ready").status_code == 405


def test_openapi_does_not_describe_database_details():
    with client(Spy()) as c:
        text = c.get("/openapi.json").text
    assert PASSWORD not in text and "odoo_dashboard_dev" not in text


def test_default_factory_is_the_existing_make_engine_and_no_second_abstraction():
    import inspect
    assert inspect.signature(server.create_app).parameters["engine_factory"].default is dbsession.make_engine


def test_make_engine_sets_timeouts_pool_limits_and_hides_parameters(monkeypatch):
    captured = {}
    monkeypatch.setattr(dbsession, "create_engine", lambda url, **kw: captured.update(url=url, **kw) or object())
    dbsession.make_engine(URL)
    assert captured["connect_args"] == {"connect_timeout": 5, "options": "-c statement_timeout=5000"}
    assert captured["pool_pre_ping"] is True and captured["pool_size"] == 3 and captured["max_overflow"] == 2
    assert captured["pool_timeout"] == 5 and captured["hide_parameters"] is True


def test_make_engine_still_refuses_non_postgresql_and_does_not_connect(no_network):
    for bad in ("sqlite://", "postgresql://u:p@h/d", "mysql://u:p@h/d"):
        with pytest.raises(dbsession.DatabaseConfigurationError):
            dbsession.make_engine(bad)
    engine = dbsession.make_engine(URL)
    assert engine.dialect.name == "postgresql" and no_network == []
    engine.dispose()


def test_settings_still_refuse_sqlite_so_the_server_can_never_be_given_one():
    from app.config import ConfigError
    with pytest.raises(ConfigError):
        load_dashboard_settings({"DASHBOARD_JWT_SECRET": SECRET, "DASHBOARD_DEV_DATABASE_URL": "sqlite:///x.db"})
