"""The shared test backend must behave like the real one under concurrency: every request gets its own database connection, the
temporary databases are isolated, and they are always removed. (Regression tests for the intermittent Stage 6B failures, which came from
all worker threads sharing one SQLite connection.)"""
import gc
import os
import threading
from collections import Counter

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from tests import auth_support
from tests.auth_support import MGMT_PW, TEST_DB_PREFIX, Env, fast_hasher, make_engine  # noqa: F401
from tests.purchase_support import PurchaseEnv

@pytest.fixture(scope="module", autouse=True)
def _databases_alive_before_this_module():
    """Other test modules may legitimately still hold engines; only what THIS module creates must be gone when it finishes."""
    gc.collect()
    with auth_support._live_lock:
        before = set(auth_support._live_dirs)
    return before


PATHS = ("/purchases/summary", "/purchases/options", "/purchases", "/purchases/sync-status")


def fire(env, headers, *, threads, rounds):
    """``threads`` threads released together, each making ``rounds`` requests cycling over the four Purchase endpoints."""
    start = threading.Barrier(threads)
    statuses, failures = Counter(), []

    def worker(index):
        start.wait()
        for n in range(rounds):
            path = PATHS[(index + n) % len(PATHS)]
            try:
                statuses[(path, env.client.get(path, headers=headers).status_code)] += 1
            except Exception as exc:                                  # a client-side crash is a failure too
                failures.append(f"{path}: {type(exc).__name__}")

    pool = [threading.Thread(target=worker, args=(i,)) for i in range(threads)]
    for t in pool:
        t.start()
    for t in pool:
        t.join()
    return statuses, failures


# ---- concurrent requests ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("threads", [4, 8])
def test_concurrent_purchase_requests_all_succeed(fast_hasher, threads):
    env = PurchaseEnv()
    try:
        headers = env.headers("mgr.one", MGMT_PW)
        statuses, failures = fire(env, headers, threads=threads, rounds=60)
        assert failures == []
        assert {status for (_path, status) in statuses} == {200}, dict(statuses)
        assert sum(statuses.values()) == threads * 60
        assert {path for (path, _s) in statuses} == set(PATHS)         # every endpoint was really exercised
    finally:
        env.engine.dispose()


def test_concurrent_requests_return_the_same_data_as_serial_requests(fast_hasher):
    env = PurchaseEnv()
    try:
        headers = env.headers("mgr.one", MGMT_PW)
        serial = {p: env.client.get(p, headers=headers).json() for p in PATHS}
        bodies, lock = [], threading.Lock()

        def worker():
            for p in PATHS * 10:
                body = env.client.get(p, headers=headers).json()
                with lock:
                    bodies.append((p, body))

        pool = [threading.Thread(target=worker) for _ in range(4)]
        [t.start() for t in pool]
        [t.join() for t in pool]
        assert len(bodies) == 4 * 40 and all(body == serial[p] for p, body in bodies)
    finally:
        env.engine.dispose()


# ---- independent connections ------------------------------------------------------------------------------------------------------
def test_simultaneous_checkouts_get_distinct_dbapi_connections(fast_hasher):
    engine = make_engine()
    ready, release = threading.Barrier(5), threading.Event()
    ids, errors = [], []

    def hold():
        try:
            with engine.connect() as connection:
                connection.execute(text("select 1"))
                ids.append(id(connection.connection.dbapi_connection))
                ready.wait(10)                                     # all five hold their connection at the same moment
                release.wait(10)
        except Exception as exc:
            errors.append(repr(exc))

    pool = [threading.Thread(target=hold) for _ in range(4)]
    [t.start() for t in pool]
    ready.wait(10)
    release.set()
    [t.join() for t in pool]
    engine.dispose()
    assert errors == [] and len(ids) == 4 and len(set(ids)) == 4


def test_a_connection_is_never_in_use_by_two_requests_at_once(fast_hasher):
    env = PurchaseEnv()
    in_use, overlaps, used, lock = set(), [], set(), threading.Lock()

    @event.listens_for(env.engine, "checkout")
    def _out(dbapi_connection, _record, _proxy):
        with lock:
            if id(dbapi_connection) in in_use:
                overlaps.append(id(dbapi_connection))
            in_use.add(id(dbapi_connection))
            used.add(id(dbapi_connection))

    @event.listens_for(env.engine, "checkin")
    def _in(dbapi_connection, _record):
        with lock:
            in_use.discard(id(dbapi_connection))

    try:
        headers = env.headers("mgr.one", MGMT_PW)
        _statuses, failures = fire(env, headers, threads=4, rounds=40)
        assert failures == [] and overlaps == []
        assert len(used) > 1                                           # concurrent requests really did use several connections
    finally:
        env.engine.dispose()


def test_the_pool_is_a_real_pool_not_one_shared_connection(fast_hasher):
    engine = make_engine()
    try:
        assert type(engine.pool).__name__ == "QueuePool" and engine.pool.size() > 1
        assert engine.dialect.name == "sqlite" and engine.url.database not in (None, "", ":memory:")
        with engine.connect() as c:
            assert c.execute(text("PRAGMA journal_mode")).scalar() == "wal"
            assert c.execute(text("PRAGMA foreign_keys")).scalar() == 1
    finally:
        engine.dispose()


# ---- isolation ---------------------------------------------------------------------------------------------------------------------
def test_each_engine_has_its_own_database(fast_hasher):
    a, b = make_engine(), make_engine()
    try:
        assert a.test_db_directory != b.test_db_directory
        with Session(a) as s:
            s.execute(text("create table marker (x integer)"))
            s.commit()
        with Session(b) as s:
            assert s.execute(text("select count(*) from sqlite_master where name = 'marker'")).scalar() == 0
    finally:
        a.dispose()
        b.dispose()


def test_two_environments_do_not_see_each_others_users(fast_hasher):
    one, two = Env(), Env()
    try:
        assert one.engine.test_db_directory != two.engine.test_db_directory
        assert one.login("admin.one", auth_support.ADMIN_PW).status_code == 200
        assert [r.event_type for r in two.audit("login_success")] == []          # the other database saw nothing
    finally:
        one.engine.dispose()
        two.engine.dispose()


# ---- clean-up ----------------------------------------------------------------------------------------------------------------------
def test_dispose_removes_the_temporary_database(fast_hasher):
    env = Env()
    directory = env.engine.test_db_directory
    assert os.path.isdir(directory) and os.path.basename(directory).startswith(TEST_DB_PREFIX)
    assert env.login("admin.one", auth_support.ADMIN_PW).status_code == 200
    env.engine.dispose()
    assert not os.path.exists(directory) and directory not in auth_support._live_dirs


def test_an_engine_that_is_never_disposed_is_still_cleaned_up(fast_hasher):
    engine = make_engine()
    directory = engine.test_db_directory
    assert os.path.isdir(directory)
    del engine
    gc.collect()
    assert not os.path.exists(directory) and directory not in auth_support._live_dirs


def test_removal_is_safe_to_repeat(fast_hasher):
    engine = make_engine()
    directory = engine.test_db_directory
    engine.dispose()
    auth_support.remove_test_db(directory)
    engine.dispose()
    assert not os.path.exists(directory)


def test_no_temporary_database_is_left_behind_by_this_module(_databases_alive_before_this_module):
    gc.collect()
    with auth_support._live_lock:
        created_here = set(auth_support._live_dirs) - _databases_alive_before_this_module
    assert [d for d in created_here if os.path.exists(d)] == [], created_here
