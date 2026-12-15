"""Stage 5b: third-party log records (root logger, SQLAlchemy, httpx, httpcore, asyncio, uvicorn) can never
print a raw message, an exception text or a traceback. Fake records only; no network, Odoo or PostgreSQL."""
import io
import logging
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core import log as L
from tests.auth_support import ADMIN_PW, Env, fast_hasher  # noqa: F401

SECRET = "SENTINEL-hunter2"
URL = "postgresql://dashboard_app:SENTINEL-pw@10.0.0.9/odoo_dashboard?search=ACME-PO-7&token=SENTINEL-tok"
EXC_TEXT = "password=SENTINEL-hunter2 " + URL
NEEDLES = ["SENTINEL", "hunter2", "ACME-PO-7", "postgresql", "dashboard_app", "search=", "token=", "http://", "https://",
           "Traceback", 'File "', "RuntimeError", "raise ", "password", "10.0.0.9", "Reset failed"]
NAMES = ["root", "sqlalchemy", "sqlalchemy.engine", "sqlalchemy.pool", "httpx", "httpcore", "httpcore.connection", "asyncio",
         "multipart", "urllib3", "some.other.lib", "uvicorn", "uvicorn.error", "uvicorn.access"]
LEVELS = [logging.WARNING, logging.ERROR, logging.CRITICAL]
_WATCHED = ["", "dashboard", *L._UVICORN_LOGGERS, *L.THIRD_PARTY_LOGGERS, "asyncio", "multipart", "urllib3", "some.other.lib",
            "httpcore.connection", "sqlalchemy.pool"]


@pytest.fixture(autouse=True)
def isolate():
    saved = {n: (list(logging.getLogger(n).handlers), logging.getLogger(n).level, logging.getLogger(n).propagate)
             for n in _WATCHED}
    primary = L._PRIMARY
    yield
    for n, (handlers, level, propagate) in saved.items():
        g = logging.getLogger(n)
        g.handlers[:] = handlers
        g.setLevel(level)
        g.propagate = propagate
    L._PRIMARY = primary


def get(name):
    return logging.getLogger("" if name == "root" else name)


def emit(name, level, with_exc):
    logger = get(name)
    if with_exc:
        try:
            raise RuntimeError(EXC_TEXT)
        except RuntimeError:
            logger.log(level, "request to %s failed: %s", URL, SECRET, exc_info=True, stack_info=True)
    else:
        logger.log(level, "request to %s failed: %s", URL, SECRET)


def setup(destination, tmp_path):
    path = tmp_path / "third.log"
    assert L.configure_logs("INFO", str(path) if destination == "file" else None) == destination
    L.protect_uvicorn_loggers()
    return path


def file_text(path):
    return Path(path).read_text() if Path(path).exists() else ""


def assert_clean(text):
    for needle in NEEDLES:
        assert needle not in text, needle


# ------------------------------------------------------------------ the main guarantee
@pytest.mark.parametrize("destination", ["stderr", "file"])
@pytest.mark.parametrize("with_exc", [False, True])
@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("name", NAMES)
def test_a_third_party_record_prints_only_its_level_and_logger_name(name, level, with_exc, destination, tmp_path, capfd):
    path = setup(destination, tmp_path)
    emit(name, level, with_exc)
    err = capfd.readouterr().err
    out = file_text(path) if destination == "file" else err
    assert_clean(err)
    assert_clean(out)
    if destination == "file":
        assert err == ""                                           # nothing leaks to the terminal either
    (line,) = out.splitlines()                                     # exactly one line: no duplicate from a second handler
    assert re.fullmatch(rf"\d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\dZ {logging.getLevelName(level)} external_log logger={re.escape(name)}", line)


@pytest.mark.parametrize("with_exc", [False, True])
def test_fake_records_with_every_unsafe_attribute_are_reduced_to_the_logger_name(with_exc, tmp_path, capfd):
    path = setup("file", tmp_path)
    rec = logging.makeLogRecord({"name": "sqlalchemy.pool", "levelno": logging.ERROR, "levelname": "ERROR",
                                 "msg": "boom %s", "args": (URL,), "exc_text": "Traceback " + EXC_TEXT,
                                 "stack_info": "stack " + SECRET, "pathname": "/home/sahil/x.py", "funcName": "secret_fn",
                                 "dash_event": "forged password=SENTINEL", "dash_fields": {"password": SECRET}})
    if with_exc:
        try:
            raise RuntimeError(EXC_TEXT)
        except RuntimeError:
            import sys
            rec.exc_info = sys.exc_info()
    logging.getLogger().handle(rec)
    text = file_text(path)
    assert_clean(text + capfd.readouterr().err)
    assert "sahil" not in text and "secret_fn" not in text and "forged" not in text
    assert text.strip().endswith("ERROR external_log logger=sqlalchemy.pool")


def test_logger_exception_and_critical_helpers_are_safe_too(tmp_path, capfd):
    path = setup("file", tmp_path)
    try:
        raise RuntimeError(EXC_TEXT)
    except RuntimeError:
        logging.getLogger("asyncio").exception("Task exception was never retrieved: %s", URL)
        logging.getLogger("httpx").critical(URL, exc_info=True)
    out = file_text(path)
    assert_clean(out + capfd.readouterr().err)
    assert [ln.split()[1:] for ln in out.splitlines()] == [["ERROR", "external_log", "logger=asyncio"],
                                                           ["CRITICAL", "external_log", "logger=httpx"]]


@pytest.mark.parametrize("name", NAMES)
def test_records_below_warning_are_invisible_even_when_a_library_lowers_its_own_level(name, tmp_path, capfd):
    path = setup("file", tmp_path)
    if name != "root":
        get(name).setLevel(logging.DEBUG)        # a library asking for chatter
    for level in (logging.DEBUG, logging.INFO):
        emit(name, level, False)
        emit(name, level, True)
    assert file_text(path) == "" and capfd.readouterr().err == ""


def test_fallback_handler_never_receives_a_third_party_record(monkeypatch, tmp_path):
    seen = []

    class Spy(logging.Handler):
        def emit(self, record):
            seen.append(record)

    spy = Spy(logging.WARNING)
    monkeypatch.setattr(logging, "lastResort", spy)
    setup("file", tmp_path)
    for name in NAMES:
        emit(name, logging.ERROR, True)
    assert seen == []


def test_the_fallback_would_have_leaked_without_the_guard(monkeypatch, capfd):
    """Documents why the guard exists: with no handler at all, Python prints the raw record."""
    root = logging.getLogger()
    saved = list(root.handlers)
    root.handlers[:] = []
    try:
        emit("sqlalchemy.pool", logging.ERROR, True)
    finally:
        root.handlers[:] = saved
    err = capfd.readouterr().err
    assert "SENTINEL" in err and "Traceback" in err


# ------------------------------------------------------------------ root logger configuration
def test_the_root_logger_has_exactly_one_safe_handler_and_level_warning(tmp_path):
    logging.getLogger().setLevel(logging.DEBUG)          # something else opened it up
    setup("stderr", tmp_path)
    root = logging.getLogger()
    assert len(root.handlers) == 1 and getattr(root.handlers[0], "dash_handler", False) and root.level == logging.WARNING
    assert root.handlers[0].level == logging.WARNING


def test_a_raw_handler_somebody_attached_to_root_is_detached_and_receives_nothing(tmp_path):
    raw = io.StringIO()
    handler = logging.StreamHandler(raw)
    logging.getLogger().addHandler(handler)
    path = setup("file", tmp_path)
    assert handler not in logging.getLogger().handlers
    emit("httpx", logging.ERROR, True)
    assert raw.getvalue() == ""
    assert_clean(file_text(path))


def test_setup_is_idempotent_and_never_duplicates_handlers_or_lines(tmp_path, capfd):
    for _ in range(4):
        path = setup("file", tmp_path)
    marked = lambda name: [h for h in get(name).handlers if getattr(h, "dash_handler", False)]
    assert len(get("root").handlers) == 1 and len(marked("root")) == 1
    assert len(marked("uvicorn")) == 1 and len(marked("uvicorn.access")) == 1 and get("uvicorn.error").handlers == []
    assert len(marked("dashboard")) == 1
    emit("asyncio", logging.ERROR, False)
    L.log_event("app", logging.INFO, "probe")
    assert len(file_text(path).splitlines()) == 2


def test_switching_destination_moves_third_party_output_with_it(tmp_path, capfd):
    path = setup("file", tmp_path)
    emit("httpx", logging.ERROR, False)
    setup("stderr", tmp_path)
    capfd.readouterr()
    emit("httpx", logging.ERROR, False)
    assert len(file_text(path).splitlines()) == 1 and "logger=httpx" in capfd.readouterr().err


def test_file_rotation_and_permissions_are_unchanged(tmp_path):
    import os
    import stat
    old = os.umask(0)
    try:
        path = setup("file", tmp_path)
        emit("httpx", logging.ERROR, False)
    finally:
        os.umask(old)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and L.MAX_LOG_BYTES == 5 * 1024 * 1024 and L.BACKUP_COUNT == 4


def test_dashboard_logger_behaviour_is_unchanged(tmp_path, capfd):
    path = setup("file", tmp_path)
    L.log_event("app", logging.INFO, "probe", status=200, password=SECRET, route="/purchases/{order_id}")
    L.log_event("http", logging.WARNING, "request", method="GET", route="/x", status=404, duration_ms=3)
    lines = file_text(path).splitlines()
    assert lines[0].endswith("INFO probe status=200 route=/purchases/{order_id}")
    assert lines[1].endswith("WARNING request method=GET route=/x status=404 duration_ms=3")
    assert SECRET not in file_text(path) and capfd.readouterr().err == ""
    assert get("dashboard").propagate is False                       # still never forwarded to the root handler (no duplicates)


# ------------------------------------------------------------------ uvicorn
def test_uvicorn_loggers_are_rebuilt_after_uvicorn_clears_them(tmp_path):
    setup("file", tmp_path)
    access = get("uvicorn.access")
    access.handlers[:] = []                  # what uvicorn does when access_log=False
    access.propagate = False
    access.setLevel(logging.NOTSET)
    L.protect_uvicorn_loggers()
    assert len(access.handlers) == 1 and getattr(access.handlers[0], "dash_handler", False)
    assert access.handlers[0].level == logging.WARNING and access.level == logging.WARNING and access.propagate is False
    assert get("uvicorn").propagate is False and get("uvicorn.error").propagate is True and get("uvicorn.error").handlers == []


def test_a_foreign_handler_on_a_uvicorn_logger_is_detached(tmp_path):
    raw = io.StringIO()
    get("uvicorn").addHandler(logging.StreamHandler(raw))
    get("uvicorn.access").addHandler(logging.StreamHandler(raw))
    path = setup("file", tmp_path)
    emit("uvicorn", logging.ERROR, True)
    emit("uvicorn.access", logging.ERROR, True)
    assert raw.getvalue() == ""
    assert_clean(file_text(path))


@pytest.mark.parametrize("name", ["uvicorn", "uvicorn.error", "uvicorn.access"])
def test_uvicorn_info_records_stay_invisible_even_if_the_level_is_raised(name, tmp_path, capfd):
    path = setup("file", tmp_path)
    get(name).setLevel(logging.INFO)
    get(name).info('127.0.0.1 - "GET /purchases?search=ACME-PO-7 HTTP/1.1" 200')
    assert file_text(path) == "" and capfd.readouterr().err == ""


def test_application_start_up_installs_the_uvicorn_guard(tmp_path, fast_hasher):
    e = Env()
    path = tmp_path / "up.log"
    L.configure_logs("INFO", str(path))
    access = get("uvicorn.access")
    access.handlers[:] = []
    with TestClient(e.app):
        assert [getattr(h, "dash_handler", False) for h in access.handlers] == [True]
        emit("uvicorn.access", logging.ERROR, True)
    out = file_text(path)
    assert_clean(out)
    assert "ERROR external_log logger=uvicorn.access" in out and "INFO app_started" in out


def test_the_real_uvicorn_runtime_configuration_keeps_the_safe_access_handler(tmp_path, capfd, fast_hasher):
    uvicorn = pytest.importorskip("uvicorn")
    e = Env()
    path = tmp_path / "rt.log"
    L.configure_logs("INFO", str(path))
    # Exactly what serve() does: create the app (done), then uvicorn applies its own logging setup.
    uvicorn.Config(e.app, log_config=L.uvicorn_log_config(), access_log=False)
    with TestClient(e.app):                  # application start-up, which runs after uvicorn's setup
        access, main, error = get("uvicorn.access"), get("uvicorn"), get("uvicorn.error")
        assert len(access.handlers) == 1 and getattr(access.handlers[0], "dash_handler", False)
        assert access.handlers[0].level == logging.WARNING and access.level == logging.WARNING and access.propagate is False
        assert len(main.handlers) == 1 and getattr(main.handlers[0], "dash_handler", False) and main.propagate is False
        assert error.handlers == [] and error.propagate is True
        capfd.readouterr()
        for name in ("uvicorn.access", "uvicorn.error", "uvicorn"):
            for level in (logging.WARNING, logging.ERROR):
                emit(name, level, False)
                emit(name, level, True)
        get("uvicorn.access").info('127.0.0.1 - "GET /purchases?search=ACME-PO-7 HTTP/1.1" 200')
        L.log_event("app", logging.INFO, "after_uvicorn")           # the dashboard handler survived uvicorn's setup
    out = file_text(path)
    assert_clean(out + capfd.readouterr().err)
    assert "INFO after_uvicorn" in out
    assert len([ln for ln in out.splitlines() if "external_log logger=uvicorn" in ln]) == 12


# ------------------------------------------------------------------ failures never break the application
def test_a_failing_primary_handler_cannot_raise_or_print(tmp_path, capfd):
    setup("file", tmp_path)

    def boom(record):
        raise RuntimeError(EXC_TEXT)

    L._PRIMARY.emit = boom
    capfd.readouterr()
    for name in NAMES:
        emit(name, logging.ERROR, True)
    L.log_event("app", logging.INFO, "probe")
    assert capfd.readouterr().err == ""


def test_third_party_records_are_dropped_silently_when_there_is_no_primary(tmp_path, capfd):
    setup("stderr", tmp_path)
    L._PRIMARY = None
    capfd.readouterr()
    emit("httpx", logging.ERROR, True)
    assert capfd.readouterr().err == ""


def test_api_operations_still_succeed_when_every_log_write_fails(tmp_path, fast_hasher, capfd):
    e = Env()
    L.configure_logs("INFO", str(tmp_path / "f.log"))
    L.protect_uvicorn_loggers()
    L._PRIMARY.emit = lambda record: (_ for _ in ()).throw(RuntimeError(EXC_TEXT))
    capfd.readouterr()
    with TestClient(e.app) as c:
        assert c.get("/health").json() == {"status": "ok"}
        assert e.login("admin.one", ADMIN_PW).status_code == 200
        assert e.login("admin.one", "wrong").status_code == 401
        emit("sqlalchemy.pool", logging.ERROR, True)
        assert c.get("/auth/me").status_code == 401
    assert capfd.readouterr().err == ""


def test_a_failing_setup_never_raises_and_falls_back_to_a_safe_handler(monkeypatch, tmp_path, capfd):
    with monkeypatch.context() as m:
        m.setattr(L, "_check_log_file", lambda path: (_ for _ in ()).throw(RuntimeError(EXC_TEXT)))
        assert L.configure_logs("INFO", str(tmp_path / "x.log")) == "stderr"
    capfd.readouterr()
    emit("httpx", logging.ERROR, True)
    err = capfd.readouterr().err
    assert_clean(err)
    assert "ERROR external_log logger=httpx" in err


def test_a_failing_root_setup_never_raises(monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(L, "_guard_root", lambda: (_ for _ in ()).throw(RuntimeError(EXC_TEXT)))
        assert L.configure_logs("INFO", None) == "stderr"


def test_a_failing_uvicorn_guard_does_not_stop_application_start_up(monkeypatch, fast_hasher):
    e = Env()
    with monkeypatch.context() as m:
        m.setattr(L, "_remove_ours", lambda logger: (_ for _ in ()).throw(RuntimeError(EXC_TEXT)))
        L.protect_uvicorn_loggers()                            # swallows the error
        with TestClient(e.app) as c:
            assert c.get("/health").status_code == 200


def test_create_app_survives_a_broken_log_setup(monkeypatch, tmp_path):
    from app import server
    from app.core.settings import load_dashboard_settings
    from tests.auth_support import JWT_SECRET
    with monkeypatch.context() as m:
        m.setattr(L, "_check_log_file", lambda path: (_ for _ in ()).throw(RuntimeError(EXC_TEXT)))
        app = server.create_app(load_dashboard_settings({"DASHBOARD_JWT_SECRET": JWT_SECRET,
                                                         "DASHBOARD_LOG_FILE": str(tmp_path / "y.log")}))
        with TestClient(app) as c:
            assert c.get("/health").json() == {"status": "ok"}
