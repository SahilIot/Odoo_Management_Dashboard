"""Stage 5: safe backend logging. Real app on in-memory SQLite, fake providers, real log files in tmp_path.
Nothing here touches a network, Odoo or PostgreSQL."""
import hashlib
import importlib
import json
import logging
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import server
from app.core import log as L
from app.core.settings import ConfigError, load_dashboard_settings
from app.db.base import Base
from app.sync.provider import FieldInfo, Page, ProviderError
from app.sync.service import SyncService
from tests.auth_support import ADMIN_PW, DB_URL, JWT_SECRET, MGMT_PW, USER_PW, Env, fast_hasher  # noqa: F401
from tests.purchase_support import PurchaseEnv

ROOT = Path(__file__).resolve().parents[1]
SECRET = "hunter2-SENTINEL-secret"
BASE = {"DASHBOARD_JWT_SECRET": JWT_SECRET}


@pytest.fixture(autouse=True)
def restore_logs():
    yield
    L.configure_logs("INFO", None)


@pytest.fixture
def logfile(tmp_path):
    path = tmp_path / "dash.log"

    def configure(level="DEBUG"):
        assert L.configure_logs(level, str(path)) == "file"
        return path
    configure.path = path
    return configure


def text(path):
    for h in logging.getLogger(L.ROOT_NAME).handlers:
        h.flush()
    return Path(path).read_text() if Path(path).exists() else ""


def lines(path, event=None):
    out = [ln for ln in text(path).splitlines() if ln]
    return [ln for ln in out if event is None or f" {event}" in ln]


# ------------------------------------------------------------------ log_event and the formatter
def test_only_allow_listed_fields_with_safe_values_are_written(logfile):
    p = logfile()
    L.log_event("app", logging.INFO, "probe", status=200, duration_ms=5, docs=True, password=SECRET, query_string="a=b",
                route="/purchases/{order_id}", model="purchase.order", reason=None, user_id=7)
    (line,) = lines(p, "probe")
    assert line.endswith("probe status=200 duration_ms=5 docs=true route=/purchases/{order_id} model=purchase.order user_id=7")
    assert SECRET not in text(p) and "password" not in text(p) and "query_string" not in text(p)


@pytest.mark.parametrize("value", ["a b", "x\nINFO forged_event", "x\r", "a=b c", "é", "x" * 65, "'; DROP", "<script>",
                                   ["list"], {"d": 1}, b"bytes", 1.5, object(), SECRET + " word"])
def test_an_unsafe_value_is_replaced_by_a_question_mark_and_can_never_forge_a_line(logfile, value):
    p = logfile()
    L.log_event("app", logging.INFO, "probe", reason=value)
    (line,) = lines(p)
    assert line.endswith("probe reason=?") and len(text(p).splitlines()) == 1


def test_a_value_whose_repr_and_str_leak_is_never_read(logfile):
    class Leaky:
        def __repr__(self):
            raise AssertionError("repr must not be called")
        __str__ = __repr__

    p = logfile()
    L.log_event("app", logging.INFO, "probe", reason=Leaky(), error_type=Leaky())
    assert lines(p)[0].endswith("probe reason=? error_type=?")


@pytest.mark.parametrize("event", ["", "Bad Event", "x" * 60, "with space", "forged\nINFO x", None, 5, "UPPER"])
def test_an_invalid_event_name_is_replaced(logfile, event):
    p = logfile()
    L.log_event("app", logging.INFO, event)
    assert lines(p)[0].endswith("INFO invalid_event")


def test_log_event_never_raises_for_any_input(logfile):
    logfile()
    for args in [("x", 10, "e"), (None, 10, "e"), ("app", "bad", "e"), ("app", 10 ** 30, "e"), (5, 5, 5)]:
        L.log_event(*args)           # must not raise
    L.log_event("app", logging.INFO, "e", **{"status": 10 ** 400})


def test_nothing_is_written_below_the_configured_level(logfile):
    p = logfile("WARNING")
    L.log_event("app", logging.INFO, "quiet")
    L.log_event("app", logging.DEBUG, "quieter")
    L.log_event("app", logging.WARNING, "loud")
    assert [ln.split()[2] for ln in lines(p)] == ["loud"]


def test_exception_type_is_the_class_name_and_never_the_message():
    assert L.exception_type(RuntimeError(SECRET)) == "RuntimeError"
    assert SECRET not in L.exception_type(ValueError(SECRET))

    class Odd(Exception):
        pass
    Odd.__name__ = "bad name with spaces"
    assert L.exception_type(Odd(SECRET)) == "Exception"


def test_a_record_from_another_logger_in_our_tree_never_prints_its_text_or_traceback(logfile):
    p = logfile()
    try:
        raise RuntimeError(SECRET)
    except RuntimeError:
        L.get_logger("rogue").error("password=%s", SECRET, exc_info=True)
    out = text(p)
    assert "external_log logger=dashboard.rogue" in out
    assert SECRET not in out and "Traceback" not in out and "password" not in out and "RuntimeError" not in out


def test_the_formatter_ignores_exc_info_and_stack_info():
    rec = logging.LogRecord("dashboard.x", logging.ERROR, "f", 1, "message " + SECRET, None, (SECRET,), None)
    rec.exc_text, rec.stack_info = "Traceback " + SECRET, "stack " + SECRET
    out = L.SafeFormatter().format(rec)
    assert SECRET not in out and "Traceback" not in out and "stack" not in out


def test_the_timestamp_is_utc_and_the_line_is_single_line(logfile):
    p = logfile()
    L.log_event("app", logging.INFO, "probe")
    line = lines(p)[0]
    stamp = line.split()[0]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", stamp)
    assert abs((datetime.now(timezone.utc) - datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).total_seconds()) < 60


# ------------------------------------------------------------------ configuration, isolation, files
def test_configuration_is_idempotent_and_replaces_handlers():
    root = logging.getLogger()
    for _ in range(4):
        L.configure_logs("INFO", None)
    ours = [h for h in logging.getLogger(L.ROOT_NAME).handlers if getattr(h, "dash_handler", False)]
    assert len(ours) == 1
    assert [getattr(h, "dash_handler", False) for h in root.handlers] == [True] and root.level == logging.WARNING
    assert logging.getLogger(L.ROOT_NAME).propagate is False


def test_reconfiguring_to_a_file_and_back_closes_the_old_file_handler(tmp_path):
    L.configure_logs("INFO", str(tmp_path / "a.log"))
    first = [h for h in logging.getLogger(L.ROOT_NAME).handlers if getattr(h, "dash_handler", False)][0]
    assert L.configure_logs("INFO", None) == "stderr"
    assert first.stream is None                                              # closed
    assert len([h for h in logging.getLogger(L.ROOT_NAME).handlers if getattr(h, "dash_handler", False)]) == 1


def test_third_party_loggers_are_held_at_warning_and_get_no_handlers():
    sentinel = {n: list(logging.getLogger(n).handlers) for n in L.THIRD_PARTY_LOGGERS}
    for n in L.THIRD_PARTY_LOGGERS:
        logging.getLogger(n).setLevel(logging.DEBUG)
    L.configure_logs("DEBUG", None)
    for n in L.THIRD_PARTY_LOGGERS:
        assert logging.getLogger(n).level == logging.WARNING and logging.getLogger(n).handlers == sentinel[n]


def test_levels_map_to_the_standard_levels():
    for name, number in (("DEBUG", 10), ("INFO", 20), ("WARNING", 30), ("ERROR", 40)):
        L.configure_logs(name, None)
        assert logging.getLogger(L.ROOT_NAME).level == number


def test_the_default_when_nothing_is_configured_is_silent():
    assert any(isinstance(h, logging.NullHandler) for h in logging.getLogger(L.ROOT_NAME).handlers)


def test_stderr_output_is_safe_and_follows_the_current_stream(capsys):
    L.configure_logs("INFO", None)
    L.log_event("app", logging.INFO, "probe", status=1, password=SECRET)
    err = capsys.readouterr().err
    assert err.strip().endswith("INFO probe status=1") and SECRET not in err


def test_the_file_is_created_with_mode_0600_whatever_the_umask(tmp_path):
    old = os.umask(0)
    try:
        path = tmp_path / "perm.log"
        L.configure_logs("INFO", str(path))
        L.log_event("app", logging.INFO, "probe")
    finally:
        os.umask(old)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_an_existing_loose_file_is_tightened_to_0600(tmp_path):
    path = tmp_path / "old.log"
    path.write_text("")
    path.chmod(0o644)
    L.configure_logs("INFO", str(path))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_rotation_limits_are_5_mb_and_5_files():
    assert L.MAX_LOG_BYTES == 5 * 1024 * 1024 and L.BACKUP_COUNT == 4
    L.configure_logs("INFO", "/nonexistent-dir-xyz/a.log")                    # fallback still works
    handlers = [h for h in logging.getLogger(L.ROOT_NAME).handlers if getattr(h, "dash_handler", False)]
    assert len(handlers) == 1


def test_rotation_keeps_at_most_five_files_all_mode_0600(tmp_path):
    path = tmp_path / "rot.log"
    old = os.umask(0)
    try:
        handler = L._SafeRotatingFileHandler(str(path), maxBytes=300, backupCount=L.BACKUP_COUNT, encoding="utf-8")
        handler.setFormatter(L.SafeFormatter())
        for i in range(400):
            handler.emit(logging.makeLogRecord({"name": "dashboard.app", "levelno": 20, "levelname": "INFO", "msg": "e",
                                                "dash_event": "probe", "dash_fields": {"run_id": str(i)}}))
        handler.close()
    finally:
        os.umask(old)
    files = sorted(tmp_path.glob("rot.log*"))
    assert 2 <= len(files) <= 5
    assert all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in files)
    assert all(f.stat().st_size <= 300 + 80 for f in files)


@pytest.mark.parametrize("make,reason", [
    (lambda t: "relative.log", "not_absolute"),
    (lambda t: str(t / "missing" / "a.log"), "no_directory"),
    (lambda t: str(t), "not_a_file"),
    (lambda t: str(t / "sub"), "not_a_file"),
])
def test_an_unusable_path_falls_back_to_stderr_with_a_fixed_reason_and_never_echoes_it(tmp_path, capsys, make, reason):
    (tmp_path / "sub").mkdir()
    path = make(tmp_path)
    assert L.configure_logs("INFO", path) == "stderr"
    err = capsys.readouterr().err
    assert f"log_file_unavailable reason={reason}" in err and str(tmp_path) not in err and "relative.log" not in err


def test_a_symlink_and_a_world_writable_directory_are_refused(tmp_path, capsys):
    real = tmp_path / "real.log"
    real.write_text("")
    link = tmp_path / "link.log"
    link.symlink_to(real)
    assert L.configure_logs("INFO", str(link)) == "stderr"
    open_dir = tmp_path / "open"
    open_dir.mkdir()
    open_dir.chmod(0o777)
    assert L.configure_logs("INFO", str(open_dir / "a.log")) == "stderr"
    err = capsys.readouterr().err
    assert "reason=symlink" in err and "reason=unsafe_directory" in err and str(tmp_path) not in err


def test_an_unreadable_directory_does_not_stop_start_up(tmp_path):
    env = Env()
    s = load_dashboard_settings({**BASE, "DASHBOARD_LOG_FILE": "/nonexistent-dir-xyz/a.log"})
    app = server.create_app(s, engine_factory=lambda url: env.engine)
    with TestClient(app) as c:
        assert c.get("/health").status_code == 200


# ------------------------------------------------------------------ settings
def test_level_defaults_follow_the_environment():
    assert load_dashboard_settings(BASE).log_level == "INFO"
    prod = {**BASE, "DASHBOARD_ENV": "production", "DASHBOARD_PROD_DATABASE_URL": DB_URL}
    assert load_dashboard_settings(prod).log_level == "WARNING"


@pytest.mark.parametrize("value,expected", [("debug", "DEBUG"), ("Info", "INFO"), (" WARNING ", "WARNING"), ("ERROR", "ERROR")])
def test_level_is_case_insensitive(value, expected):
    assert load_dashboard_settings({**BASE, "DASHBOARD_LOG_LEVEL": value}).log_level == expected


@pytest.mark.parametrize("value", ["TRACE", "CRITICAL", "0", "10", "verbose", "info;x"])
def test_an_invalid_level_is_refused_without_echoing_it(value):
    with pytest.raises(ConfigError) as ei:
        load_dashboard_settings({**BASE, "DASHBOARD_LOG_LEVEL": value})
    assert value not in str(ei.value)


def test_debug_is_refused_in_production_but_allowed_in_development():
    prod = {**BASE, "DASHBOARD_ENV": "production", "DASHBOARD_PROD_DATABASE_URL": DB_URL, "DASHBOARD_LOG_LEVEL": "DEBUG"}
    with pytest.raises(ConfigError):
        load_dashboard_settings(prod)
    assert load_dashboard_settings({**BASE, "DASHBOARD_LOG_LEVEL": "DEBUG"}).log_level == "DEBUG"


@pytest.mark.parametrize("value", ["relative.log", "./a.log", "/var/log/../etc/x.log", "/tmp/dir/", "/tmp/a\x00b.log",
                                   "/tmp/a\nb.log", " /tmp/a.log", "/tmp/a.log ", "/" + "a" * 600, "~/a.log"])
def test_a_bad_log_file_text_is_refused_without_echoing_it(value):
    with pytest.raises(ConfigError) as ei:
        load_dashboard_settings({**BASE, "DASHBOARD_LOG_FILE": value})
    assert value.strip() not in str(ei.value) or not value.strip()


def test_a_log_file_is_optional_in_production_and_never_shown_in_repr():
    prod = {**BASE, "DASHBOARD_ENV": "production", "DASHBOARD_PROD_DATABASE_URL": DB_URL}
    assert load_dashboard_settings(prod).log_file is None                 # missing file never blocks start-up
    s = load_dashboard_settings({**prod, "DASHBOARD_LOG_FILE": "/var/log/dash-secret-path.log"})
    assert s.log_file == "/var/log/dash-secret-path.log" and "dash-secret-path" not in repr(s) + str(s)


def test_a_blank_log_setting_counts_as_not_set_and_typos_are_still_rejected():
    s = load_dashboard_settings({**BASE, "DASHBOARD_LOG_FILE": "  ", "DASHBOARD_LOG_LEVEL": ""})
    assert s.log_file is None and s.log_level == "INFO"
    for typo in ("DASHBOARD_LOG_LVL", "DASHBOARD_LOGFILE", "DASHBOARD_LOG_PATH"):
        with pytest.raises(ConfigError):
            load_dashboard_settings({**BASE, typo: "x"})


# ------------------------------------------------------------------ request logging
def test_requests_are_logged_with_method_route_template_status_and_duration(logfile):
    e = PurchaseEnv()
    p = logfile()
    h = e.headers("mgr.one", MGMT_PW)
    e.client.get("/purchases/receipts/nem-delayed", headers=h)
    (line,) = lines(p, "request")[-1:]
    assert re.search(r"INFO request method=GET route=/receipts/nem-delayed status=200 duration_ms=\d+$", line)


def test_query_strings_paths_headers_bodies_and_client_addresses_never_reach_the_log(logfile):
    e = PurchaseEnv()
    p = logfile()
    h = e.headers("mgr.one", MGMT_PW)
    e.client.get("/purchases/receipts/nem-delayed", params={"search": "SENTINELSEARCH", "supplier_id": 11}, headers=h)
    e.client.get("/purchases/987654", headers=h)
    e.client.get("/no/such/SENTINELPATH?token=SENTINELTOKEN", headers=h)
    e.client.post("/auth/login", json={"username": "SENTINELUSER", "password": SECRET})
    e.client.post("/auth/login", content=b"{bad json " + SECRET.encode(), headers={"content-type": "application/json"})
    out = text(p)
    for needle in ("SENTINELSEARCH", "supplier_id", "987654", "SENTINELPATH", "SENTINELTOKEN", "SENTINELUSER", SECRET,
                   "Authorization", "Bearer", "testclient", "testserver", "127.0.0.1", "?", "user-agent", "content-type"):
        assert needle not in out, needle
    assert "route=/receipts/nem-delayed " in out + " " and "route=unmatched status=404" in out
    assert "route=/auth/login status=422" in out


def test_status_levels_and_quiet_health_probes(logfile):
    e = PurchaseEnv()
    p = logfile("INFO")
    e.client.get("/health")
    e.client.get("/health/ready")
    assert lines(p, "request") == []                                    # probes are DEBUG only
    e.client.get("/auth/me")                                            # 401
    assert "WARNING request method=GET route=/auth/me status=401" in text(p)
    L.configure_logs("DEBUG", str(logfile.path))
    e.client.get("/health")
    assert "DEBUG request method=GET route=/health status=200" in text(logfile.path)


def test_all_methods_are_mapped_to_a_known_value(logfile):
    e = PurchaseEnv()
    p = logfile()
    for method in ("PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"):
        e.client.request(method, "/health")
    e.client.request("PROPFIND", "/health")
    out = text(p)
    assert "method=PUT" in out and "method=OTHER" in out and "PROPFIND" not in out


def test_startup_and_shutdown_events_carry_no_address_or_secret(logfile):
    e = Env()
    p = logfile("INFO")
    L.configure_logs("INFO", str(logfile.path))
    with TestClient(e.app):
        pass
    out = text(p)
    assert "INFO app_started environment=development docs=true db_configured=true" in out and "INFO app_stopped" in out
    for needle in (DB_URL, "dashboard_app", "odoo_dashboard_dev", "localhost", "5432", JWT_SECRET, "postgresql"):
        assert needle not in out


# ------------------------------------------------------------------ authentication and authorisation events
def test_login_events_never_contain_credentials_usernames_or_tokens(logfile, fast_hasher):
    e = Env()
    p = logfile()
    L.configure_logs("DEBUG", str(logfile.path))
    e.login("admin.one", "wrong-Typed-Password-77")
    e.login("ghost.user", "wrong-Typed-Password-77")
    token = e.token("admin.one", ADMIN_PW)
    e.client.post("/auth/logout", headers={"Authorization": f"Bearer {token}"})
    out = text(p)
    assert "WARNING login_failed reason=bad_password user_id=" in out and "WARNING login_failed reason=unknown_user\n" in out + "\n"
    assert "INFO login_success user_id=" in out and "INFO logout user_id=" in out
    for needle in ("admin.one", "ghost.user", "Admin@Example.com", ADMIN_PW, "wrong-Typed-Password-77", token, "Bearer", "eyJ",
                   "argon2", "password=", JWT_SECRET):
        assert needle not in out, needle


def test_lockout_and_access_denials_are_logged_without_personal_data(logfile, fast_hasher):
    e = PurchaseEnv()
    p = logfile()
    L.configure_logs("DEBUG", str(logfile.path))
    for _ in range(6):
        e.login("mgr.one", "bad-password-attempt")
    assert e.login("mgr.one", MGMT_PW).status_code == 401              # locked: behaviour unchanged
    e.client.get("/purchases/receipts/nem-delayed", headers=e.headers("quality.user", USER_PW))
    out = text(p)
    assert "login_failed reason=locked" in out and "WARNING access_denied reason=" in out and "role=department_user" in out
    for needle in ("mgr.one", "quality.user", "bad-password-attempt", MGMT_PW, USER_PW):
        assert needle not in out


def test_authentication_and_authorisation_behaviour_is_unchanged_with_logging_on(logfile, fast_hasher):
    logfile()
    e = PurchaseEnv()
    L.configure_logs("DEBUG", str(logfile.path))
    assert e.login("mgr.one", "nope").json() == {"detail": "Not authenticated"} and e.login("mgr.one", "nope").status_code == 401
    assert e.client.get("/purchases/receipts/nem-delayed").status_code == 401
    assert e.client.get("/purchases/receipts/nem-delayed", headers={"Authorization": "Bearer not.a.token"}).status_code == 401
    assert e.client.get("/purchases/receipts/nem-delayed", headers=e.headers("quality.user", USER_PW)).status_code == 403
    assert e.client.get("/purchases/receipts/nem-delayed", headers=e.headers("purchase.user", USER_PW)).status_code == 200
    assert e.client.get("/purchases/does-not-exist", headers=e.headers("mgr.one", MGMT_PW)).status_code == 404
    assert e.client.get("/admin/users", headers=e.headers("mgr.one", MGMT_PW)).status_code == 403
    assert {a.event_type for a in e.audit()} >= {"login_failure", "login_success", "access_denied"}   # audit rows still written


# ------------------------------------------------------------------ errors: no messages, no tracebacks
def boom_env(logfile, exc):
    e = Env()
    p = logfile()
    L.configure_logs("DEBUG", str(logfile.path))

    @e.app.get("/t/boom/{item}")
    def boom(item: int):
        raise exc

    c = TestClient(e.app)               # raise_server_exceptions defaults to True: the catch-all must prevent it
    return p, e, c


@pytest.mark.parametrize("exc", [RuntimeError("password=" + SECRET), KeyError(SECRET), ValueError(f"postgresql://u:{SECRET}@h/db"),
                                 ZeroDivisionError(SECRET), Exception(SECRET)])
def test_an_unexpected_exception_gives_a_generic_500_and_logs_only_its_type(logfile, exc):
    p, e, c = boom_env(logfile, exc)
    r = c.get("/t/boom/5?token=" + SECRET)
    assert r.status_code == 500 and r.json() == {"detail": "Internal server error"}
    assert r.headers["cache-control"] == "no-store" and SECRET not in r.text
    out = text(p)
    assert f"ERROR unhandled_error method=GET route=/t/boom/{{item}} error_type={type(exc).__name__}" in out
    assert "ERROR request method=GET route=/t/boom/{item} status=500" in out
    for needle in (SECRET, "Traceback", 'File "', "password", "postgresql", "line ", "raise "):
        assert needle not in out, needle


def test_http_exceptions_and_registered_handlers_are_not_swallowed(logfile):
    e = Env()
    p = logfile()
    L.configure_logs("DEBUG", str(logfile.path))

    @e.app.get("/t/teapot")
    def teapot():
        raise HTTPException(status_code=418, detail="short and stout")

    @e.app.get("/t/forbidden")
    def forbidden():
        raise HTTPException(status_code=403, detail="Forbidden", headers={"X-Test": "1"})

    c = TestClient(e.app)
    r = c.get("/t/teapot")
    assert r.status_code == 418 and r.json() == {"detail": "short and stout"}
    r = c.get("/t/forbidden")
    assert r.status_code == 403 and r.json() == {"detail": "Forbidden"} and r.headers["x-test"] == "1"
    assert c.get("/t/missing").status_code == 404 and c.get("/t/boom/x").status_code == 404
    r = c.post("/auth/login", json={"username": 5})
    assert r.status_code == 422 and SECRET not in r.text
    assert "unhandled_error" not in text(p)


def test_a_database_error_is_a_generic_503_logged_by_type_only(logfile):
    e = Env()
    p = logfile()
    L.configure_logs("DEBUG", str(logfile.path))

    @e.app.get("/t/db")
    def db():
        raise OperationalError(f"SELECT password FROM users WHERE x='{SECRET}'", {"p": SECRET}, Exception(f"FATAL password {SECRET}"))

    r = TestClient(e.app).get("/t/db")
    assert r.status_code == 503 and r.json() == {"detail": "Service unavailable"}
    out = text(p)
    assert "ERROR database_error method=GET route=/t/db error_type=OperationalError" in out
    assert SECRET not in out and "SELECT" not in out and "FATAL" not in out


def test_engine_creation_failure_and_missing_database_are_logged_without_text(logfile):
    p = logfile()
    app = server.create_app(load_dashboard_settings({**BASE, "DASHBOARD_DEV_DATABASE_URL": DB_URL}),
                            engine_factory=lambda url: (_ for _ in ()).throw(RuntimeError(url + SECRET)))
    L.configure_logs("DEBUG", str(logfile.path))
    c = TestClient(app)
    assert c.get("/auth/me", headers={"Authorization": "Bearer x"}).status_code == 503
    app2 = server.create_app(load_dashboard_settings(BASE))
    L.configure_logs("DEBUG", str(logfile.path))
    assert TestClient(app2).get("/auth/me", headers={"Authorization": "Bearer x"}).status_code == 503
    out = text(p)
    assert "ERROR database_unavailable error_type=RuntimeError" in out and "WARNING database_not_configured" in out
    for needle in (SECRET, DB_URL, "dashboard_app", "postgresql"):
        assert needle not in out


def test_readiness_failure_is_logged_by_type_only_and_the_response_is_unchanged(logfile):
    p = logfile()
    app = server.create_app(load_dashboard_settings({**BASE, "DASHBOARD_DEV_DATABASE_URL": DB_URL}),
                            engine_factory=lambda url: (_ for _ in ()).throw(OSError(f"FATAL {SECRET} {url}")))
    L.configure_logs("DEBUG", str(logfile.path))
    r = TestClient(app).get("/health/ready")
    assert r.status_code == 503 and r.json() == {"status": "unavailable"}
    out = text(p)
    assert "WARNING readiness_failed error_type=OSError" in out
    assert SECRET not in out and DB_URL not in out and "FATAL" not in out


def test_an_error_after_the_response_has_started_is_logged_and_not_re_raised(logfile):
    p = logfile()

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise RuntimeError(SECRET)

    sent = []

    async def send(message):
        sent.append(message)

    import asyncio
    asyncio.run(server.RequestLogMiddleware(inner)({"type": "http", "method": "GET", "path": "/x"}, None, send))
    assert [m["type"] for m in sent] == ["http.response.start"]                      # no second start, no exception
    assert "unhandled_error" in text(p) and SECRET not in text(p)


def test_non_http_scopes_pass_straight_through():
    seen = []

    async def inner(scope, receive, send):
        seen.append(scope["type"])

    import asyncio
    asyncio.run(server.RequestLogMiddleware(inner)({"type": "lifespan"}, None, None))
    assert seen == ["lifespan"]


# ------------------------------------------------------------------ logging failures never break the application
class ExplodingHandler(logging.Handler):
    def emit(self, record):
        raise RuntimeError("handler exploded " + SECRET)


def test_a_failing_handler_cannot_break_requests_login_or_responses(capfd, fast_hasher):
    e = Env()
    logger = logging.getLogger(L.ROOT_NAME)
    logger.setLevel(logging.DEBUG)
    bad = ExplodingHandler()
    logger.addHandler(bad)
    try:
        assert e.login("admin.one", ADMIN_PW).status_code == 200
        assert e.login("admin.one", "wrong").status_code == 401
        assert TestClient(e.app).get("/health").json() == {"status": "ok"}
    finally:
        logger.removeHandler(bad)
    assert SECRET not in capfd.readouterr().err


def test_logging_itself_raising_cannot_break_requests(monkeypatch, fast_hasher):
    e = Env()

    def raiser(*a, **k):
        raise RuntimeError(SECRET)

    with monkeypatch.context() as m:
        m.setattr(logging.Logger, "log", raiser)
        m.setattr(L, "get_logger", raiser)               # even resolving the logger can fail
        assert e.login("admin.one", ADMIN_PW).status_code == 200
        assert e.login("admin.one", "x").status_code == 401
        assert TestClient(e.app).get("/health").status_code == 200


def test_a_closed_or_full_log_file_stays_silent_and_requests_still_work(logfile, capfd, fast_hasher):
    logfile()
    e = Env()
    L.configure_logs("DEBUG", str(logfile.path))
    for h in logging.getLogger(L.ROOT_NAME).handlers:
        if getattr(h, "dash_handler", False):
            h.stream.close()                                         # every later write raises ValueError
    assert e.login("admin.one", ADMIN_PW).status_code == 200
    assert e.client.get("/auth/me", headers=e.headers("admin.one", ADMIN_PW)).status_code == 200
    assert "Logging error" not in capfd.readouterr().err


# ------------------------------------------------------------------ sync events
class FakeProvider:
    source_environment = "TEST"

    def __init__(self, pages=1, error=None):
        self.pages, self.error, self.calls = pages, error, 0

    def discover_fields(self, model):
        return {"name": FieldInfo("name", "char"), "write_date": FieldInfo("write_date", "datetime"),
                "id": FieldInfo("id", "integer")}

    def fetch_page(self, model, fields, *, after_id, after_write_date, incremental, limit):
        self.calls += 1
        if self.error is not None:
            raise self.error
        base = (after_id or 0)
        rows = [{"id": base + i + 1, "name": f"VENDOR-SENTINEL-{base + i + 1}", "write_date": "2026-12-01 00:00:00"}
                for i in range(limit)]
        return Page(rows, self.calls < self.pages)


def sync_env():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def make_sync(provider, **kw):
    return SyncService(sync_env(), provider, approved_fields={"project.task": ("name",)},
                       clock=lambda: datetime(2026, 12, 15, tzinfo=timezone.utc), page_size=2, **kw)


def test_a_successful_sync_logs_start_and_finish_with_counts_only(logfile):
    p = logfile()
    res = make_sync(FakeProvider(pages=2)).sync_model("project.task")
    assert res.status == "success" and res.records_seen == 4
    start, = lines(p, "sync_started")
    done, = lines(p, "sync_finished")
    assert re.search(r"INFO sync_started model=project\.task mode=full run_id=\d+$", start)
    assert re.search(r"INFO sync_finished model=project\.task mode=full run_id=\d+ status=success pages=2 seen=4 inserted=4 updated=0 duration_ms=\d+$", done)
    assert "VENDOR-SENTINEL" not in text(p)


def test_a_partial_sync_is_a_warning(logfile):
    p = logfile()
    res = make_sync(FakeProvider(pages=9), max_pages=2).sync_model("project.task")
    assert res.status == "partial"
    assert "WARNING sync_finished" in text(p) and "status=partial pages=2" in text(p)


@pytest.mark.parametrize("error,code,etype", [
    (ProviderError("timeout", "SECRET-PROVIDER-TEXT " + SECRET), "timeout", None),
    (RuntimeError("raw " + SECRET), "internal_error", "RuntimeError"),
    (OperationalError("SELECT 1", {}, Exception(SECRET)), "database_error", "OperationalError"),
])
def test_a_failed_sync_logs_the_code_and_type_never_the_message(logfile, error, code, etype):
    p = logfile()
    res = make_sync(FakeProvider(error=error)).sync_model("project.task")
    assert res.status == "failed" and res.error_code == code
    (line,) = lines(p, "sync_failed")
    assert f"ERROR sync_failed model=project.task mode=full" in line and f"error_code={code}" in line
    assert (f"error_type={etype}" in line) == (etype is not None)
    out = text(p)
    for needle in (SECRET, "SECRET-PROVIDER-TEXT", "SELECT", "Traceback"):
        assert needle not in out


def test_sync_results_and_stored_state_are_identical_with_logging_off_and_on(logfile):
    plain = make_sync(FakeProvider(pages=2)).sync_model("project.task")
    logfile()
    logged = make_sync(FakeProvider(pages=2)).sync_model("project.task")
    strip = lambda r: (r.model, r.mode, r.status, r.pages_fetched, r.records_seen, r.records_inserted, r.records_updated)
    assert strip(plain) == strip(logged)


def test_sync_still_works_when_logging_fails(monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(logging.Logger, "log", lambda *a, **k: (_ for _ in ()).throw(RuntimeError(SECRET)))
        assert make_sync(FakeProvider(pages=2)).sync_model("project.task").status == "success"


# ------------------------------------------------------------------ the complete leak sweep
def test_a_full_session_never_leaks_secrets_into_the_log_file_or_stderr(logfile, capfd, fast_hasher):
    e = PurchaseEnv()
    p = logfile()
    L.configure_logs("DEBUG", str(logfile.path))
    needles = [ADMIN_PW, MGMT_PW, USER_PW, JWT_SECRET, DB_URL, "dashboard_app", "odoo_dashboard_dev", "postgresql", "argon2",
               "Bearer", "eyJ", "Authorization", "admin.one", "mgr.one", "purchase.user", "Admin@Example.com", "Alpha Ltd",
               "Beta GmbH", "Buyer Anna", "Buyer Ben", "SECRET-NOTE", "TOKEN-XYZ", "evil.example", "SENTINELSEARCH",
               "P004", "P001", "Traceback", 'File "', "password=", "access_token"]
    tok = e.token("admin.one", ADMIN_PW)
    needles.append(tok)
    e.login("admin.one", "wrong-Typed-Password-77")
    e.login("ghost.user", "wrong-Typed-Password-77")
    mg = e.headers("mgr.one", MGMT_PW)
    for path in ("/purchases/receipts/nem-delayed",):
        e.client.get(path, params={"search": "SENTINELSEARCH"}, headers=mg)
    e.client.get("/purchases/receipts/nem-delayed", headers=e.headers("quality.user", USER_PW))
    e.client.post("/admin/users", headers={"Authorization": f"Bearer {tok}"},
                  json={"username": "log.test", "password": "Brand-New-Password-3", "role": "management"})
    needles += ["Brand-New-Password-3", "log.test"]
    e.client.post("/auth/logout", headers={"Authorization": f"Bearer {tok}"})
    e.client.get("/auth/me", headers={"Authorization": "Bearer not.a.token"})
    e.client.post("/auth/login", json={"username": SECRET, "password": SECRET})
    needles.append(SECRET)
    blob = text(p) + capfd.readouterr().err
    assert len(blob.splitlines()) > 15
    for needle in needles:
        assert needle not in blob, needle
    for line in blob.splitlines():                       # every line has exactly the safe shape
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ (DEBUG|INFO|WARNING|ERROR) [a-z_]+( [a-z_]+=[A-Za-z0-9_.:/{}\-?]*)*", line), line


# ------------------------------------------------------------------ uvicorn configuration
def test_the_uvicorn_log_config_routes_through_the_safe_formatter_and_disables_access_lines():
    cfg = L.uvicorn_log_config()
    assert cfg["loggers"]["uvicorn.access"]["handlers"] == ["safe"] and cfg["loggers"]["uvicorn.access"]["propagate"] is False
    assert cfg["loggers"]["uvicorn.access"]["level"] == "WARNING"
    assert cfg["loggers"]["uvicorn"]["level"] == "WARNING" and cfg["disable_existing_loggers"] is False
    for dotted in (cfg["formatters"]["safe"]["()"], cfg["handlers"]["safe"]["class"]):
        module, _, name = dotted.rpartition(".")
        assert getattr(importlib.import_module(module), name)
    json.dumps(cfg)


# ------------------------------------------------------------------ source guards
def code_only(path):
    s = Path(path).read_text()
    s = re.sub(r'"""[\s\S]*?"""', "", s)
    return re.sub(r"(?m)#.*$", "", s)


def test_only_the_log_module_imports_the_standard_logging_module():
    for f in (ROOT / "app").rglob("*.py"):
        if f == ROOT / "app" / "core" / "log.py":
            continue
        assert not re.search(r"^\s*(import logging|from logging)", f.read_text(), re.M), f


def test_the_log_module_has_no_traceback_exc_info_or_message_formatting():
    code = code_only(ROOT / "app" / "core" / "log.py")
    for banned in ("exc_info", "import traceback", "formatException", "format_exc", ".exception(", "getMessage", "str(exc)",
                   "repr(", "os.environ", "getenv", "import socket", "import requests", "import httpx", "xmlrpc", "import sqlalchemy"):
        assert banned not in code, banned


def test_the_desktop_has_no_logging_and_the_server_does_not_import_the_sync_layer():
    for f in (ROOT / "desktop").rglob("*.py"):
        assert not re.search(r"logging|logger|app\.core\.log", code_only(f)), f
    assert "app.sync" not in code_only(ROOT / "app" / "server.py")


def test_the_frozen_connector_is_byte_identical():
    digest = hashlib.sha256((ROOT / "app" / "sync" / "rpc_transport.py").read_bytes()).hexdigest()
    assert digest.startswith("f26b294f513e2a12c944")


def test_no_log_call_passes_free_text_or_exceptions():
    for f in (ROOT / "app").rglob("*.py"):
        code = code_only(f)
        for call in re.findall(r"log_event\((.*?)\)\s*$", code, re.M | re.S):
            assert not re.search(r"str\(exc\)|exc\.message|exc\.args|repr\(|\.message|\bexc\b(?!\))", call.replace("exception_type(exc)", "")), (f, call)
