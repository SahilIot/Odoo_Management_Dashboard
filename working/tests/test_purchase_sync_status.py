"""Stage 3: the read-only Purchase "last sync status" endpoint. Synthetic sync_runs rows, in-memory SQLite, real auth and scope
code; no Odoo, no PostgreSQL, no sync is run."""
import inspect
import json
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.models.sync import OdooRecord, SyncRun, SyncState
from tests.auth_support import MGMT_PW, T0, fast_hasher  # noqa: F401
from tests.purchase_support import PurchaseEnv

ROOT = Path(__file__).resolve().parents[1]
URL = "/purchases/sync-status"
ALLOWED_USERS = ["admin.one", "mgr.one", "purchase.user"]
DENIED_USERS = ["quality.user", "project.user", "maintenance.user", "helpdesk.user"]
KEYS = {"state", "latest_attempt", "last_success", "stale_after_seconds"}
ATTEMPT_KEYS = {"status", "mode", "started_at", "finished_at", "records_seen", "error_code"}
SUCCESS_KEYS = {"mode", "started_at", "finished_at", "records_seen"}


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv()
    yield e
    e.engine.dispose()


def add_run(env, *, status="success", started=0, finished=None, model="purchase.order", mode="full", seen=100, code=None,
            message=None):
    """``started`` is minutes after the test clock's T0; ``finished`` defaults to 5 minutes later unless the run is running."""
    began = T0 + timedelta(minutes=started)
    done = None if status == "running" else (T0 + timedelta(minutes=started + 5) if finished is None else T0 + timedelta(minutes=finished))
    with Session(env.engine) as s:
        run = SyncRun(source_environment="TEST", model=model, mode=mode, status=status, started_at=began, finished_at=done,
                      records_seen=seen, error_code=code, error_message=message)
        s.add(run)
        s.commit()
        return run.id


def at(env, minutes):
    env.clock.now = T0 + timedelta(minutes=minutes)


def status(env, who="mgr.one"):
    r = env.get(URL, who)
    assert r.status_code == 200, r.text
    return r.json()


# ---- no history ----------------------------------------------------------------------------------------------------------------
def test_no_sync_history(env):
    body = status(env)
    assert body == {"state": "never_synced", "latest_attempt": None, "last_success": None, "stale_after_seconds": 3600}


def test_runs_of_other_models_do_not_count_as_history(env):
    for model in ("project.task", "maintenance.request", "quality.alert", "helpdesk.ticket"):
        add_run(env, model=model, status="success", started=1)
        add_run(env, model=model, status="failed", started=2, code="database_error")
    assert status(env)["state"] == "never_synced"


# ---- success / failure / partial -----------------------------------------------------------------------------------------------
def test_successful_sync(env):
    add_run(env, status="success", started=10, seen=20308)
    at(env, 60)
    body = status(env)
    assert body["state"] == "success" and set(body) == KEYS
    assert set(body["latest_attempt"]) == ATTEMPT_KEYS and set(body["last_success"]) == SUCCESS_KEYS
    assert body["latest_attempt"] == {"status": "success", "mode": "full", "started_at": "2026-12-14T10:10:00Z",
                                      "finished_at": "2026-12-14T10:15:00Z", "records_seen": 20308, "error_code": None}
    assert body["last_success"] == {"mode": "full", "started_at": "2026-12-14T10:10:00Z", "finished_at": "2026-12-14T10:15:00Z",
                                    "records_seen": 20308}


def test_failed_sync_after_a_previous_success_reports_both(env):
    add_run(env, status="success", started=10, seen=500)
    add_run(env, status="failed", started=70, seen=40, code="database_error", mode="incremental")
    at(env, 120)
    body = status(env)
    assert body["state"] == "failed"
    assert body["latest_attempt"]["status"] == "failed" and body["latest_attempt"]["error_code"] == "database_error"
    assert body["latest_attempt"]["mode"] == "incremental" and body["latest_attempt"]["records_seen"] == 40
    assert body["last_success"]["started_at"] == "2026-12-14T10:10:00Z" and body["last_success"]["records_seen"] == 500


def test_failed_sync_without_a_previous_success(env):
    add_run(env, status="failed", started=10, code="timeout")
    at(env, 30)
    body = status(env)
    assert body["state"] == "failed" and body["last_success"] is None
    assert body["latest_attempt"]["error_code"] == "timeout"


def test_partial_sync_is_not_reported_as_a_success(env):
    add_run(env, status="success", started=10, seen=100)
    add_run(env, status="partial", started=70, seen=50_000)
    at(env, 120)
    body = status(env)
    assert body["state"] == "partial" and body["latest_attempt"]["status"] == "partial"
    assert body["last_success"]["records_seen"] == 100                                  # the partial run is not the success


def test_a_partial_sync_alone_has_no_last_success(env):
    add_run(env, status="partial", started=10)
    at(env, 20)
    body = status(env)
    assert body["state"] == "partial" and body["last_success"] is None


# ---- running / interrupted ----------------------------------------------------------------------------------------------------
def test_recent_running_sync(env):
    add_run(env, status="running", started=10)
    at(env, 40)
    body = status(env)
    assert body["state"] == "running" and body["latest_attempt"]["finished_at"] is None


def test_running_exactly_at_the_threshold_is_still_running_and_one_second_past_is_interrupted(env):
    add_run(env, status="running", started=0)
    env.clock.now = T0 + timedelta(hours=1)
    assert status(env)["state"] == "running"                                            # the service reaps only strictly older rows
    env.clock.now = T0 + timedelta(hours=1, seconds=1)
    assert status(env)["state"] == "interrupted"


def test_interrupted_running_sync_keeps_the_previous_success(env):
    add_run(env, status="success", started=0, seen=77)
    add_run(env, status="running", started=30)
    at(env, 30 + 61)
    body = status(env)
    assert body["state"] == "interrupted" and body["latest_attempt"]["status"] == "running"
    assert body["last_success"]["records_seen"] == 77


def test_reporting_an_interrupted_run_does_not_change_it(env):
    run_id = add_run(env, status="running", started=0)
    at(env, 600)
    assert status(env)["state"] == "interrupted"
    with Session(env.engine) as s:
        row = s.get(SyncRun, run_id)
        assert row.status == "running" and row.error_code is None and row.finished_at is None


def test_the_threshold_is_the_sync_services_own_default_and_is_not_declared_twice(env):
    from app.sync import purchase_cache
    from app.sync.service import SyncService
    default = inspect.signature(SyncService.__init__).parameters["stale_after"].default
    assert purchase_cache.STALE_AFTER == default == timedelta(hours=1)
    assert status(env)["stale_after_seconds"] == int(default.total_seconds())
    for rel in ("app/sync/purchase_cache.py", "app/purchases/service.py", "app/api/purchases.py"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "timedelta(hours" not in text and "3600" not in text and "hours=1" not in text, rel


# ---- latest attempt: ordering and tie-breaking --------------------------------------------------------------------------------
def test_latest_attempt_is_the_newest_started_at_not_the_highest_id(env):
    add_run(env, status="failed", started=100, code="timeout")                         # inserted first, started last
    add_run(env, status="success", started=10)                                          # higher id, older start
    at(env, 150)
    body = status(env)
    assert body["state"] == "failed" and body["latest_attempt"]["started_at"] == "2026-12-14T11:40:00Z"
    assert body["last_success"]["started_at"] == "2026-12-14T10:10:00Z"


def test_equal_start_times_are_broken_by_the_higher_id(env):
    add_run(env, status="success", started=10, seen=1)
    add_run(env, status="failed", started=10, seen=2, code="bad_response")
    at(env, 30)
    body = status(env)
    assert body["state"] == "failed" and body["latest_attempt"]["records_seen"] == 2
    assert body["last_success"]["records_seen"] == 1


def test_the_latest_success_is_chosen_independently_by_started_at_then_id(env):
    add_run(env, status="success", started=50, seen=1)
    add_run(env, status="success", started=10, seen=2)
    add_run(env, status="success", started=50, seen=3)                                  # same start as the first, higher id wins
    add_run(env, status="failed", started=90, code="timeout")
    at(env, 120)
    assert status(env)["last_success"]["records_seen"] == 3


def test_a_success_hidden_behind_failures_and_other_models_is_still_found(env):
    add_run(env, status="success", started=1, seen=9)
    for minute in range(2, 8):
        add_run(env, status="failed", started=minute, code="timeout")
        add_run(env, model="project.task", status="success", started=minute)
    at(env, 30)
    body = status(env)
    assert body["state"] == "failed" and body["last_success"]["records_seen"] == 9


# ---- source and model restriction ---------------------------------------------------------------------------------------------
def test_the_queries_filter_on_the_test_source_and_the_purchase_model(env):
    seen = []
    headers = env.headers("mgr.one", MGMT_PW)
    event.listen(env.engine, "before_cursor_execute", lambda conn, cur, stmt, params, ctx, many: seen.append((stmt, params)))
    assert env.client.get(URL, headers=headers).status_code == 200
    runs = [(s, p) for s, p in seen if "sync_runs" in s]
    assert len(runs) == 2                                                               # latest attempt and latest success only
    for sql, params in runs:
        assert "source_environment" in sql and "model" in sql and "LIMIT" in sql
        assert "TEST" in params and "purchase.order" in params
        assert " ".join(sql.split()).count("ORDER BY sync_runs.started_at DESC, sync_runs.id DESC") == 1     # explicit tie-break


def test_the_database_refuses_a_non_test_source_label(env):
    with Session(env.engine) as s:
        s.add(SyncRun(source_environment="PROD", model="purchase.order", mode="full", status="success", started_at=T0))
        with pytest.raises(Exception):
            s.commit()


# ---- sanitisation -------------------------------------------------------------------------------------------------------------
def test_unknown_error_codes_are_reported_as_other(env):
    add_run(env, status="failed", started=10, code="password=hunter2 host=secret-db")
    at(env, 20)
    body = status(env)
    assert body["latest_attempt"]["error_code"] == "other"
    assert "hunter2" not in json.dumps(body) and "secret-db" not in json.dumps(body)


@pytest.mark.parametrize("code", ["stale_run", "database_error", "internal_error", "no_approved_fields", "bad_response", "timeout",
                                  "auth_failed", "connection_failed"])
def test_allowlisted_error_codes_pass_through(env, code):
    add_run(env, status="failed", started=10, code=code)
    at(env, 20)
    assert status(env)["latest_attempt"]["error_code"] == code


def test_error_messages_are_never_returned(env):
    add_run(env, status="failed", started=10, code="internal_error", message="Traceback: api_key=SECRET-KEY-123 at /home/x")
    add_run(env, status="success", started=1, message="SECRET-NOTE-ON-SUCCESS")
    at(env, 20)
    r = env.get(URL)
    assert "SECRET-KEY-123" not in r.text and "Traceback" not in r.text and "SECRET-NOTE" not in r.text
    assert "error_message" not in r.text and "message" not in r.json()["latest_attempt"]


def test_an_unexpected_mode_or_status_is_never_echoed_or_trusted(env, monkeypatch):
    from types import SimpleNamespace

    from app.auth.roles import Role
    from app.auth.scope import DepartmentScope
    from app.purchases import service
    odd = SimpleNamespace(status="exploded", mode="<script>", started_at=T0, finished_at=None, records_seen=-5, error_code="x y z")
    monkeypatch.setattr(service, "purchase_sync_runs", lambda session, scope: (odd, SimpleNamespace(mode="rm -rf", started_at=T0,
                                                                                                   finished_at=T0, records_seen=None)))
    with Session(env.engine) as s:
        body = service.sync_status(s, DepartmentScope.for_user(Role.ADMINISTRATOR, None), T0)
    assert body["state"] == "failed"                                                    # an unknown status is never shown as success
    assert body["latest_attempt"]["mode"] is None and body["latest_attempt"]["records_seen"] == 0
    assert body["latest_attempt"]["error_code"] == "other" and body["last_success"]["mode"] is None
    assert body["last_success"]["records_seen"] == 0


def test_an_unexpected_status_is_never_returned_by_the_endpoint(env, monkeypatch):
    from types import SimpleNamespace

    from app.purchases import service
    odd = SimpleNamespace(status="exploded; DROP TABLE", mode="full", started_at=T0, finished_at=T0, records_seen=3,
                          error_code=None)
    monkeypatch.setattr(service, "purchase_sync_runs", lambda session, scope: (odd, None))
    r = env.get(URL)
    assert r.status_code == 200 and "exploded" not in r.text and "DROP" not in r.text
    body = r.json()
    assert body["state"] == "failed" and body["latest_attempt"]["status"] == "failed"
    assert body["latest_attempt"]["status"] in {"running", "success", "partial", "failed"}


@pytest.mark.parametrize("raw", ["", "SUCCESS", "Running", "queued", None, 0, "success "])
def test_only_the_four_known_statuses_pass_through(raw):
    from app.purchases import service
    assert service._known_status(raw) == "failed"
    for known in ("running", "success", "partial", "failed"):
        assert service._known_status(known) == known


def test_every_status_in_the_response_is_one_of_the_four_known_values(env):
    for status in ("success", "partial", "failed"):
        add_run(env, status=status, started={"success": 1, "partial": 2, "failed": 3}[status], code="timeout" if status == "failed" else None)
        at(env, 30)
        assert status_of(env) == status
        env_reset(env)


def status_of(env):
    return env.get(URL).json()["latest_attempt"]["status"]


def env_reset(env):
    with Session(env.engine) as s:
        for row in s.scalars(select(SyncRun)):
            s.delete(row)
        s.commit()


# ---- datetime normalisation (the app clock is timezone-aware: authentication itself rejects a naive clock with 401, so a
# naive ``now`` is exercised on the service function only) ------------------------------------------------------------------------------------------------
def _call(now):
    from app.auth.roles import Role
    from app.auth.scope import DepartmentScope
    from app.purchases import service
    return service.sync_status(_Session.s, DepartmentScope.for_user(Role.ADMINISTRATOR, None), now)


class _Session:
    s = None


@pytest.mark.parametrize("minutes,expected", [(60, "running"), (61, "interrupted")])
def test_a_naive_now_is_taken_as_utc_and_does_not_crash(env, minutes, expected):
    add_run(env, status="running", started=0)
    with Session(env.engine) as s:
        _Session.s = s
        naive = (T0 + timedelta(minutes=minutes)).replace(tzinfo=None)
        assert naive.tzinfo is None
        assert _call(naive)["state"] == expected
        assert _call(naive) == _call(T0 + timedelta(minutes=minutes))                 # same answer as the aware UTC value


@pytest.mark.parametrize("minutes,expected", [(60, "running"), (61, "interrupted")])
def test_a_non_utc_aware_now_is_converted_before_comparing(env, minutes, expected):
    from datetime import timezone as tz
    add_run(env, status="running", started=0)
    ist = tz(timedelta(hours=5, minutes=30))
    with Session(env.engine) as s:
        _Session.s = s
        now = (T0 + timedelta(minutes=minutes)).astimezone(ist)
        assert now.utcoffset() == timedelta(hours=5, minutes=30)
        assert _call(now)["state"] == expected
        assert _call(now) == _call(T0 + timedelta(minutes=minutes))


def test_naive_stored_times_are_taken_as_utc_and_output_stays_utc(env):
    from types import SimpleNamespace

    from app.purchases import service
    naive_start = T0.replace(tzinfo=None)
    run = SimpleNamespace(status="running", mode="full", started_at=naive_start, finished_at=None, records_seen=1, error_code=None)
    assert service._sync_state(run, T0 + timedelta(minutes=90)) == "interrupted"
    assert service._sync_state(run, (T0 + timedelta(minutes=30)).replace(tzinfo=None)) == "running"
    assert service._when(naive_start) == "2026-12-14T10:00:00Z"
    from datetime import timezone as tz
    assert service._when(T0.astimezone(tz(timedelta(hours=5, minutes=30)))) == "2026-12-14T10:00:00Z"


def test_every_allowlisted_code_is_a_short_plain_identifier():
    from app.purchases import service
    for code in service.SYNC_ERROR_CODES:
        assert code.replace("_", "").isalpha() and code == code.lower() and len(code) <= 32


# ---- no writes ----------------------------------------------------------------------------------------------------------------
def test_the_endpoint_writes_nothing(env):
    add_run(env, status="success", started=1)
    add_run(env, status="running", started=5)
    at(env, 500)

    def snapshot():
        with Session(env.engine) as s:
            return repr([(r.id, r.status, str(r.finished_at), r.error_code, r.records_seen) for r in s.scalars(select(SyncRun).order_by(SyncRun.id))]
                        + [(r.id, json.dumps(r.data, sort_keys=True), str(r.last_synced_at)) for r in s.scalars(select(OdooRecord).order_by(OdooRecord.id))]
                        + [(r.model, str(r.last_success_at)) for r in s.scalars(select(SyncState))])
    headers = env.headers("mgr.one", MGMT_PW)
    before, statements = snapshot(), []
    event.listen(env.engine, "before_cursor_execute", lambda conn, cur, stmt, params, ctx, many: statements.append(stmt))
    assert env.client.get(URL, headers=headers).status_code == 200
    assert snapshot() == before
    assert statements and all(s.lstrip().upper().startswith("SELECT") for s in statements)


def test_the_route_is_get_only(env):
    headers = env.headers("mgr.one", MGMT_PW)
    for method in ("post", "put", "patch", "delete"):
        assert getattr(env.client, method)(URL, headers=headers).status_code in (404, 405)


# ---- authentication and Purchase access ---------------------------------------------------------------------------------------
def test_the_endpoint_requires_authentication(env):
    assert env.client.get(URL).status_code == 401
    assert env.client.get(URL, headers={"Authorization": "Bearer not.a.token"}).status_code == 401
    assert env.client.get(URL, headers={"Authorization": "Basic abc"}).status_code == 401


@pytest.mark.parametrize("who", ALLOWED_USERS)
def test_administrator_management_and_purchase_users_can_read(env, who):
    r = env.get(URL, who)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store" and set(r.json()) == KEYS


@pytest.mark.parametrize("who", DENIED_USERS)
def test_other_departments_get_403_an_audit_row_and_no_data(env, who):
    add_run(env, status="failed", started=1, code="database_error")
    before = len(env.audit("access_denied"))
    r = env.get(URL, who)
    assert r.status_code == 403 and r.json() == {"detail": "Forbidden"}
    assert len(env.audit("access_denied")) == before + 1


def test_the_fixed_path_is_not_swallowed_by_the_order_id_route(env):
    assert env.get(URL).status_code == 200 and env.get("/purchases/4").json()["id"] == 4
    assert env.get("/purchases/sync-status/1").status_code in (404, 405)


def test_the_cache_function_fails_closed_without_purchase_access(env):
    from app.auth.roles import Department
    from app.auth.scope import DepartmentScope
    from app.sync.purchase_cache import purchase_sync_runs
    add_run(env, status="success", started=1)
    with Session(env.engine) as s:
        assert purchase_sync_runs(s, DepartmentScope(frozenset({Department.QUALITY}))) == (None, None)
        assert purchase_sync_runs(s, DepartmentScope(frozenset())) == (None, None)
        latest, success = purchase_sync_runs(s, DepartmentScope(frozenset({Department.PURCHASE})))
        assert latest is not None and success is not None


def test_existing_responses_are_unchanged_by_the_new_route(env):
    assert set(env.get("/purchases/summary").json()) >= {"total", "truncated", "record_limit", "data_as_of", "link"}
    assert "state" not in env.get("/purchases/summary").json()
    assert set(env.get("/purchases").json()) == {"items", "total", "page", "page_size", "pages", "link", "truncated", "record_limit"}
