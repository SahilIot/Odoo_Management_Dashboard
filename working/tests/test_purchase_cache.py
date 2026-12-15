"""Stage 6A: the shared Purchase order cache. Synthetic data only (in-memory SQLite, fake clocks, no Odoo, no PostgreSQL)."""
import threading
import time
from datetime import timedelta

import pytest
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.auth.roles import Department, Role
from app.auth.scope import DepartmentScope
from app.models.sync import OdooRecord, SyncRun
from app.purchases import cache as cache_module
from app.purchases import service
from app.purchases.cache import MAX_STALE, TTL, OrderCache, get_order_cache
from app.sync import purchase_cache
from tests.auth_support import MGMT_PW, T0, fast_hasher  # noqa: F401
from tests.purchase_support import PurchaseEnv, ROWS

BASE = "/purchases/intelligence"
MGMT = DepartmentScope.for_user(Role.MANAGEMENT, None)
PURCHASE_ONLY = DepartmentScope.for_user(Role.DEPARTMENT_USER, Department.PURCHASE)
HELPDESK_ONLY = DepartmentScope.for_user(Role.DEPARTMENT_USER, Department.HELPDESK)


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv()
    yield e
    e.engine.dispose()


@pytest.fixture
def loads(monkeypatch):
    """Counts how often the whole order set is loaded from the database."""
    calls = []
    real = service.load_orders_flagged

    def counted(session, scope):
        calls.append(scope)
        return real(session, scope)

    monkeypatch.setattr(service, "load_orders_flagged", counted)
    return calls


def db_error(*_a, **_k):
    raise OperationalError("SELECT secret_table", {}, Exception("password=hunter2 host=10.0.0.9"))


def ok(env, path, who="mgr.one", **params):
    r = env.get(path, who, **params)
    assert r.status_code == 200, r.text
    return r.json()


def add_run(env, status="success", minutes=0):
    with Session(env.engine) as s:
        s.add(SyncRun(source_environment="TEST", model="purchase.order", mode="incremental", status=status,
                      started_at=T0 + timedelta(minutes=minutes - 1), finished_at=None if status == "running" else T0 + timedelta(minutes=minutes),
                      records_seen=9))
        s.commit()


def page_refresh(env, who="mgr.one"):
    """What the Purchase page does on one refresh, plus the four analytics views."""
    for path in ("/purchases/summary", "/purchases/options", "/purchases/status-distribution", "/purchases",
                 BASE + "/overview", BASE + "/late", BASE + "/suppliers", BASE + "/follow-up"):
        assert env.get(path, who).status_code == 200


# ======================================================================== shared loading
def test_a_whole_page_refresh_loads_the_orders_once(env, loads):
    page_refresh(env)
    assert len(loads) == 1
    page_refresh(env)
    assert len(loads) == 1


def test_a_cache_hit_reads_only_small_aggregates(env):
    cache, statements = OrderCache(), []
    with Session(env.engine) as s:
        event.listen(env.engine, "before_cursor_execute", lambda *a: statements.append(a[2]))
        first = cache.get(s, MGMT, env.clock())
        loaded = len(statements)
        statements.clear()
        second = cache.get(s, MGMT, env.clock())
    assert (first.cache_state, second.cache_state) == ("fresh", "hit")
    assert len(statements) == 3 and loaded == 5            # fingerprint + two sync-run lookups; a load also reads rows and as-of
    assert not any("odoo_records.data" in q for q in statements)
    assert second.orders is first.orders                   # the same parsed tuple, not a copy


def test_snapshots_are_immutable_tuples(env):
    snap = OrderCache().get(Session(env.engine), MGMT, env.clock())
    assert isinstance(snap.orders, tuple) and len(snap.orders) == 9


def test_each_application_has_its_own_cache(fast_hasher):
    a, b = PurchaseEnv(), PurchaseEnv()
    try:
        class Req:
            def __init__(self, app):
                self.app = app
        assert get_order_cache(Req(a.app)) is get_order_cache(Req(a.app))
        assert get_order_cache(Req(a.app)) is not get_order_cache(Req(b.app))
    finally:
        a.engine.dispose()
        b.engine.dispose()


def test_responses_are_identical_with_a_warm_and_a_cold_cache(env):
    cold = {p: env.get(p, "mgr.one").json() for p in ("/purchases/summary", "/purchases/options", "/purchases/status-distribution")}
    cold_list = env.get("/purchases", "mgr.one", page_size=100).json()
    env.app.state.purchase_order_cache.clear()
    assert env.get("/purchases/summary", "mgr.one").json() == cold["/purchases/summary"]
    assert env.get("/purchases/options", "mgr.one").json() == cold["/purchases/options"]
    assert env.get("/purchases", "mgr.one", page_size=100).json() == cold_list


# ======================================================================== expiry and invalidation
def test_entry_expires_after_the_time_limit(env, loads):
    ok(env, BASE + "/overview")
    env.clock.now = T0 + TTL - timedelta(seconds=1)
    assert ok(env, BASE + "/overview")["meta"]["cache"] == {**ok(env, BASE + "/overview")["meta"]["cache"], "state": "hit"}
    assert len(loads) == 1
    env.clock.now = T0 + TTL
    body = ok(env, BASE + "/overview")
    assert len(loads) == 2 and body["meta"]["cache"]["state"] == "fresh" and body["meta"]["cache"]["age_seconds"] == 0


def test_cache_info_reports_age_and_limit(env):
    ok(env, BASE + "/overview")
    env.clock.now = T0 + timedelta(seconds=42)
    c = ok(env, BASE + "/overview")["meta"]["cache"]
    assert (c["state"], c["age_seconds"], c["max_age_seconds"], c["stale"]) == ("hit", 42, 60, False)
    assert c["loaded_at"] == "2026-12-14T10:00:00Z"


def test_a_successful_sync_invalidates_the_cache(env, loads):
    assert ok(env, BASE + "/overview")["meta"]["sync_state"] == "never_synced"
    add_run(env, "success", minutes=1)
    body = ok(env, BASE + "/overview")
    assert len(loads) == 2 and body["meta"]["sync_state"] == "success" and body["meta"]["cache"]["state"] == "fresh"


def test_new_or_changed_rows_from_a_sync_are_visible_immediately(env, loads):
    assert ok(env, "/purchases/summary")["total"] == 9
    with Session(env.engine) as s:
        s.add(OdooRecord(source_environment="TEST", model="purchase.order", odoo_id=77, data={"id": 77, "name": "P077", "state": "draft"},
                         odoo_write_date="2026-12-14 09:59:00", first_seen_at=env.clock(), last_synced_at=env.clock() + timedelta(seconds=5)))
        s.commit()
    assert ok(env, "/purchases/summary")["total"] == 10 and len(loads) == 2


def test_a_resync_that_changes_no_row_count_still_invalidates(env, loads):
    ok(env, BASE + "/overview")
    with Session(env.engine) as s:
        for r in s.query(OdooRecord).filter(OdooRecord.model == "purchase.order"):
            r.last_synced_at = env.clock() + timedelta(seconds=30)
        s.commit()
    ok(env, BASE + "/overview")
    assert len(loads) == 2


def test_a_started_or_failed_sync_run_invalidates_the_cache(env, loads):
    add_run(env, "success", minutes=-30)
    ok(env, BASE + "/overview")
    add_run(env, "running", minutes=0)
    assert ok(env, BASE + "/overview")["meta"]["sync_state"] == "running" and len(loads) == 2


def test_a_deleted_row_invalidates_the_cache(env, loads):
    assert ok(env, "/purchases/summary")["total"] == 9
    with Session(env.engine) as s:
        s.query(OdooRecord).filter(OdooRecord.model == "purchase.order", OdooRecord.odoo_id == 1).delete()
        s.commit()
    assert ok(env, "/purchases/summary")["total"] == 8 and len(loads) == 2


def test_changing_the_record_limit_invalidates_the_cache(env, loads, monkeypatch):
    assert ok(env, BASE + "/overview")["meta"]["truncated"] is False
    monkeypatch.setattr(purchase_cache, "MAX_ORDERS", 5)
    m = ok(env, BASE + "/overview")["meta"]
    assert m["truncated"] is True and m["record_limit"] == 5 and len(loads) == 2


def test_a_clock_that_moves_backwards_forces_a_reload(env, loads):
    ok(env, BASE + "/overview")
    env.clock.now = T0 - timedelta(minutes=5)
    ok(env, BASE + "/overview")
    assert len(loads) == 2


# ======================================================================== scope isolation
def test_scopes_have_separate_entries(env, loads):
    ok(env, BASE + "/overview", "mgr.one")
    ok(env, BASE + "/overview", "purchase.user")
    ok(env, BASE + "/overview", "admin.one")
    cache = env.app.state.purchase_order_cache
    assert len(cache._entries) == 2 and len(loads) == 2      # management and administrator have the identical full scope
    assert {tuple(e) for e in cache._entries} == {("HELPDESK", "MAINTENANCE", "PROJECT", "PURCHASE", "QUALITY"), ("PURCHASE",)}
    ok(env, BASE + "/overview", "mgr.one")
    ok(env, BASE + "/overview", "purchase.user")
    assert len(loads) == 2


def test_a_scope_without_purchase_never_reaches_the_cache_or_the_database():
    class Boom:
        def __getattr__(self, name):
            raise AssertionError("the database must not be touched")

        def execute(self, *a, **k):
            raise AssertionError("the database must not be touched")

        scalars = execute

    cache = OrderCache()
    snap = cache.get(Boom(), HELPDESK_ONLY, T0)
    assert snap.orders == () and snap.truncated is False and snap.as_of is None and cache._entries == {}


def test_a_warm_cache_is_never_served_to_a_scope_without_purchase(env):
    cache = OrderCache()
    with Session(env.engine) as s:
        assert len(cache.get(s, MGMT, env.clock()).orders) == 9
        assert cache.get(s, HELPDESK_ONLY, env.clock()).orders == ()
        assert cache.get(s, DepartmentScope(frozenset()), env.clock()).orders == ()
        assert len(cache.get(s, PURCHASE_ONLY, env.clock()).orders) == 9


def test_denied_users_do_not_warm_or_read_the_cache(env, loads):
    ok(env, BASE + "/overview", "mgr.one")
    for path in ("/purchases/summary", "/purchases", BASE + "/late", BASE + "/follow-up"):
        assert env.get(path, "helpdesk.user").status_code == 403
    assert len(loads) == 1


def test_least_recently_used_scope_is_dropped(env, monkeypatch):
    monkeypatch.setattr(cache_module, "MAX_ENTRIES", 1)
    cache = OrderCache()
    with Session(env.engine) as s:
        cache.get(s, MGMT, env.clock())
        cache.get(s, PURCHASE_ONLY, env.clock())
    assert list(cache._entries) == [("PURCHASE",)]


# ======================================================================== failed database reads
def warm(env):
    ok(env, BASE + "/overview")


def test_new_endpoints_flag_old_data_when_the_database_fails(env, monkeypatch):
    warm(env)
    monkeypatch.setattr(purchase_cache, "purchase_fingerprint", db_error)
    env.clock.now = T0 + timedelta(minutes=2)
    for path in ("/overview", "/late", "/suppliers", "/follow-up"):
        m = ok(env, BASE + path)["meta"]
        assert m["cache"]["state"] == "stale" and m["cache"]["stale"] is True and m["cache"]["stale_reason"] == "database_unavailable"
        assert m["cache"]["age_seconds"] == 120 and m["complete"] is False and "stale_cache_database_unavailable" in m["incomplete_reasons"]


def test_old_endpoints_never_serve_stale_data(env, monkeypatch):
    warm(env)
    env.clock.now = T0 + timedelta(minutes=2)
    monkeypatch.setattr(purchase_cache, "purchase_fingerprint", db_error)
    for path in ("/purchases/summary", "/purchases", "/purchases/options", "/purchases/status-distribution"):
        r = env.get(path, "mgr.one")
        assert r.status_code == 503 and "hunter2" not in r.text and "secret_table" not in r.text


def test_stale_data_is_not_served_after_the_grace_period(env, monkeypatch):
    warm(env)
    monkeypatch.setattr(purchase_cache, "purchase_fingerprint", db_error)
    env.clock.now = T0 + MAX_STALE
    assert env.get(BASE + "/overview", "mgr.one").status_code == 200           # exactly at the limit
    env.clock.now = T0 + MAX_STALE + timedelta(seconds=1)
    r = env.get(BASE + "/overview", "mgr.one")
    assert r.status_code == 503 and "hunter2" not in r.text


def test_a_database_failure_with_a_cold_cache_is_an_error_not_empty_data(env, monkeypatch):
    monkeypatch.setattr(purchase_cache, "purchase_fingerprint", db_error)
    r = env.get(BASE + "/overview", "mgr.one")
    assert r.status_code == 503 and "total" not in r.json()


def test_a_failed_reload_keeps_the_previous_entry_and_flags_it(env, monkeypatch, loads):
    warm(env)
    add_run(env, "success", minutes=1)                                          # the fingerprint changes: a reload is needed
    real = service.load_orders_flagged
    monkeypatch.setattr(service, "load_orders_flagged", db_error)
    m = ok(env, BASE + "/late")["meta"]
    assert m["cache"]["stale"] is True and env.get("/purchases/summary", "mgr.one").status_code == 503
    monkeypatch.setattr(service, "load_orders_flagged", real)
    fresh = ok(env, BASE + "/late")["meta"]
    assert fresh["cache"]["state"] == "fresh" and fresh["cache"]["stale"] is False and fresh["sync_state"] == "success"


def test_recovery_after_a_database_failure_returns_fresh_complete_data(env, monkeypatch):
    add_run(env, "success", minutes=-1)
    warm(env)
    real = purchase_cache.purchase_fingerprint
    monkeypatch.setattr(purchase_cache, "purchase_fingerprint", db_error)
    assert ok(env, BASE + "/overview")["meta"]["cache"]["stale"] is True
    monkeypatch.setattr(purchase_cache, "purchase_fingerprint", real)
    m = ok(env, BASE + "/overview")["meta"]
    assert m["cache"]["stale"] is False and m["complete"] is True


def test_errors_that_are_not_database_errors_are_not_swallowed(env, monkeypatch):
    warm(env)

    def bug(*_a, **_k):
        raise RuntimeError("programming error")

    monkeypatch.setattr(purchase_cache, "purchase_fingerprint", bug)
    with pytest.raises(RuntimeError):
        OrderCache().get(Session(env.engine), MGMT, env.clock(), allow_stale=True)


# ======================================================================== concurrency
def test_concurrent_requests_share_one_load(monkeypatch):
    calls = []

    def slow_load(session, scope):
        calls.append(1)
        time.sleep(0.2)
        return [], False

    monkeypatch.setattr(service, "load_orders_flagged", slow_load)
    monkeypatch.setattr(purchase_cache, "purchase_fingerprint", lambda s, sc: (0, 0, None, None, None))
    monkeypatch.setattr(purchase_cache, "purchase_sync_runs", lambda s, sc: (None, None))
    monkeypatch.setattr(purchase_cache, "purchase_as_of", lambda s, sc: None)
    cache, results = OrderCache(), []
    threads = [threading.Thread(target=lambda: results.append(cache.get(None, MGMT, T0).cache_state)) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(calls) == 1 and sorted(results) == ["fresh"] + ["hit"] * 7
