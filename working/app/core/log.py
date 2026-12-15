"""Safe application logging (standard library only).

Rules that make a log line safe by construction:

* A line is an event name plus a few allow-listed ``key=value`` fields. Free text is never logged: no
  exception message, no traceback, no request body, no header, no query string, no client address, no
  username, no purchase-order data. ``exception_type`` is the only thing ever taken from an exception.
* ``log_event`` can never raise and can never turn a working request into a failing one.
* The ``dashboard`` logger tree and the ROOT logger both write through the same safe formatter. The root
  logger is configured on purpose, so a record from any library that propagates to it (SQLAlchemy, httpx,
  httpcore, asyncio and so on) can never reach Python's fallback handler, which would print the raw message
  and the full traceback. A third-party record becomes one line: time, level, ``external_log`` and the
  logger name. Its text, arguments, exception and stack are never read. The root level is WARNING and the
  root handler also drops anything below WARNING, so ordinary library chatter stays invisible.
* Any handler somebody else attached to the root logger is detached (not closed) when the setup is applied,
  because it would print raw text. Setup is idempotent: our handlers are replaced, never stacked.
* Uvicorn clears the handlers of ``uvicorn.access`` when its access log is switched off, and it does so
  after the application is created. ``protect_uvicorn_loggers`` therefore runs again at application start-up
  (lifespan) and installs the safe handler on the uvicorn loggers. Uvicorn access lines stay invisible:
  they are INFO records, and both the logger and the handler stop below WARNING.
* A log file is created with mode 0600 and rotated at 5 MB, keeping 5 files.
* A missing or unusable log file never prevents start-up: the safe stderr handler is used instead.
"""
from __future__ import annotations

import logging
import os
import re
import stat
import sys
import time
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from typing import Any

ROOT_NAME = "dashboard"
LEVELS: dict[str, int] = {"DEBUG": logging.DEBUG, "INFO": logging.INFO, "WARNING": logging.WARNING, "ERROR": logging.ERROR}
MAX_LOG_BYTES = 5 * 1024 * 1024
BACKUP_COUNT = 4                      # the live file plus four rotated files = 5 files of at most 5 MB
FILE_MODE = 0o600
THIRD_PARTY_LOGGERS = ("sqlalchemy", "sqlalchemy.engine", "httpx", "httpcore", "uvicorn", "uvicorn.error", "uvicorn.access")

# Keys that may appear in a log line, and the only value shapes that may follow them.
ALLOWED_FIELDS = frozenset({
    "environment", "docs", "db_configured", "method", "route", "status", "duration_ms", "user_id", "role",
    "department", "reason", "model", "mode", "run_id", "pages", "seen", "inserted", "updated", "error_code",
    "error_type", "destination", "required",
})
_EVENT = re.compile(r"[a-z][a-z0-9_]{0,47}")
_SAFE_TEXT = re.compile(r"[A-Za-z0-9_.:/{}\-]{0,64}")
_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_ROUTE = re.compile(r"/[A-Za-z0-9_./{}\-]{0,63}")
UNMATCHED = "unmatched"
_MARKER = "dash_handler"
_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")
_PRIMARY: logging.Handler | None = None    # where every safe line goes: the file, or standard error


def get_logger(part: str | None = None) -> logging.Logger:
    return logging.getLogger(ROOT_NAME if not part else f"{ROOT_NAME}.{part}")


# Until configured, the tree is silent (no "last resort" output) and never reaches the root logger.
_root = get_logger()
_root.propagate = False
if not any(isinstance(h, logging.NullHandler) for h in _root.handlers):
    _root.addHandler(logging.NullHandler())


def _clean_value(value: Any) -> str | None:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and _SAFE_TEXT.fullmatch(value):
        return value
    return None


def clean_fields(fields: dict[str, Any]) -> dict[str, str]:
    """Allow-listed keys only; any value that is not a plain number, bool or short safe token becomes ``?``."""
    out: dict[str, str] = {}
    for key, value in fields.items():
        if key not in ALLOWED_FIELDS or value is None:
            continue
        out[key] = _clean_value(value) or "?"
    return out


def log_event(part: str, level: int, event: str, **fields: Any) -> None:
    """Record one event. Never raises, whatever the inputs or the handlers do."""
    try:
        logger = get_logger(part)
        if not logger.isEnabledFor(level):
            return
        name = event if isinstance(event, str) and _EVENT.fullmatch(event) else "invalid_event"
        logger.log(level, name, extra={"dash_event": name, "dash_fields": clean_fields(fields)})
    except Exception:
        return


def exception_type(exc: BaseException) -> str:
    """The class name only. The message and traceback are deliberately never read."""
    name = type(exc).__name__
    return name if _SAFE_TEXT.fullmatch(name) else "Exception"


def route_template(scope: dict) -> str:
    """The matched route pattern (``/purchases/{order_id}``), never the real path or query string."""
    try:
        route = scope.get("route")
        path = getattr(route, "path", None)
        if isinstance(path, str) and _ROUTE.fullmatch(path):
            return path
    except Exception:
        pass
    return UNMATCHED


def safe_method(method: Any) -> str:
    return method if isinstance(method, str) and method in _METHODS else "OTHER"


class SafeFormatter(logging.Formatter):
    """One line: UTC time, level, event, fields. It never prints a message, exception or stack."""

    def format(self, record: logging.LogRecord) -> str:
        stamp = datetime.fromtimestamp(record.created, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        event = getattr(record, "dash_event", None)
        if isinstance(event, str) and _EVENT.fullmatch(event):
            fields = getattr(record, "dash_fields", None)
            pairs = "".join(f" {k}={v}" for k, v in fields.items()) if isinstance(fields, dict) else ""
            return f"{stamp} {record.levelname} {event}{pairs}"
        # A record from another library: only its level and logger name, never its text.
        name = record.name if _SAFE_TEXT.fullmatch(record.name or "") else "other"
        return f"{stamp} {record.levelname} external_log logger={name}"


class _StderrHandler(logging.Handler):
    """Writes to whatever ``sys.stderr`` is at the moment of the write. A failure is silent."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            print(self.format(record), file=sys.stderr, flush=True)
        except Exception:
            return

    def handleError(self, record: logging.LogRecord) -> None:  # never print "--- Logging error ---"
        return


class _SafeRotatingFileHandler(RotatingFileHandler):
    """Creates every file with mode 0600 (including after a rotation) and stays silent on write errors."""

    def _open(self):  # type: ignore[override]
        stream = open(self.baseFilename, self.mode, encoding=self.encoding, errors=self.errors,
                      opener=lambda path, flags: os.open(path, flags, FILE_MODE))
        try:
            os.chmod(self.baseFilename, FILE_MODE)
        except OSError:
            pass
        return stream

    def handleError(self, record: logging.LogRecord) -> None:
        return


def uvicorn_log_config(level_name: str = "WARNING") -> dict:
    """A ``log_config`` for uvicorn that routes its own records through the safe formatter (no message text)."""
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"safe": {"()": "app.core.log.SafeFormatter"}},
        "handlers": {"safe": {"class": "app.core.log._StderrHandler", "formatter": "safe"}},
        "loggers": {
            "uvicorn": {"handlers": ["safe"], "level": "WARNING", "propagate": False},
            "uvicorn.error": {"level": "WARNING", "propagate": True},
            "uvicorn.access": {"handlers": ["safe"], "level": "WARNING", "propagate": False},
        },
    }


def _check_log_file(path: str) -> str | None:
    """A fixed reason code if the path may not be used, else None. Never returns or echoes the path."""
    if not isinstance(path, str) or not path.startswith("/") or "\x00" in path:
        return "not_absolute"
    directory, name = os.path.split(path)
    if not name or name in (".", ".."):
        return "not_a_file"
    try:
        if os.path.islink(path):
            return "symlink"
        info = os.stat(directory)
        if not stat.S_ISDIR(info.st_mode):
            return "no_directory"
        if info.st_mode & stat.S_IWOTH:
            return "unsafe_directory"
        if os.path.lexists(path):
            existing = os.stat(path)
            if not stat.S_ISREG(existing.st_mode):
                return "not_a_file"
    except OSError:
        return "no_directory"
    return None


def _remove_ours(logger: logging.Logger) -> None:
    for handler in list(logger.handlers):
        if getattr(handler, _MARKER, False):
            logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass


def _detach_foreign(logger: logging.Logger) -> None:
    """Detach (without closing: they are not ours) every handler that is not one of ours."""
    for handler in list(logger.handlers):
        if not getattr(handler, _MARKER, False):
            logger.removeHandler(handler)


class _Forwarder(logging.Handler):
    """Passes every record of a third-party logger on to the primary safe handler (one file, one rotation).

    It is the only handler on the root logger and on the uvicorn loggers. ``level`` is WARNING, so a record
    below WARNING is dropped whatever level the library gave its own logger.
    """

    def emit(self, record: logging.LogRecord) -> None:
        try:
            target = _PRIMARY
            if target is not None:
                target.handle(record)
        except Exception:
            return

    def handleError(self, record: logging.LogRecord) -> None:
        return


def _forwarder() -> logging.Handler:
    handler = _Forwarder(logging.WARNING)
    setattr(handler, _MARKER, True)
    return handler


def _ensure_primary() -> None:
    global _PRIMARY
    if _PRIMARY is None:
        handler = _StderrHandler()
        handler.setFormatter(SafeFormatter())
        setattr(handler, _MARKER, True)
        _PRIMARY = handler


def _guard_root() -> None:
    """Root logger: only our forwarder, level WARNING. Never leaves a raw handler (or the fallback) in play."""
    root = logging.getLogger()
    _remove_ours(root)
    _detach_foreign(root)
    root.addHandler(_forwarder())
    root.setLevel(logging.WARNING)


def protect_uvicorn_loggers() -> None:
    """Make the uvicorn loggers safe, whatever uvicorn did to them. Safe to call repeatedly; never raises.

    Call it AFTER uvicorn has applied its own logging setup (application start-up does). ``uvicorn`` and
    ``uvicorn.access`` get the forwarder and do not propagate; ``uvicorn.error`` propagates to ``uvicorn``.
    """
    try:
        _ensure_primary()
        for name in _UVICORN_LOGGERS:
            logger = logging.getLogger(name)
            _remove_ours(logger)
            _detach_foreign(logger)
            logger.setLevel(logging.WARNING)
        for name in ("uvicorn", "uvicorn.access"):
            logger = logging.getLogger(name)
            logger.addHandler(_forwarder())
            logger.propagate = False
        logging.getLogger("uvicorn.error").propagate = True
    except Exception:
        return


def _apply(level: str, log_file: str | None) -> str:
    global _PRIMARY
    logger = get_logger()
    _remove_ours(logger)
    logger.setLevel(LEVELS.get(level, logging.INFO))
    logger.propagate = False
    for name in THIRD_PARTY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)

    problem: str | None = None
    handler: logging.Handler | None = None
    destination = "stderr"
    if log_file:
        problem = _check_log_file(log_file)
        if problem is None:
            try:
                handler = _SafeRotatingFileHandler(log_file, maxBytes=MAX_LOG_BYTES, backupCount=BACKUP_COUNT,
                                                   encoding="utf-8", delay=False)
                destination = "file"
            except Exception:
                handler, problem = None, "open_failed"
    if handler is None:
        handler = _StderrHandler()
    handler.setFormatter(SafeFormatter())
    setattr(handler, _MARKER, True)
    logger.addHandler(handler)
    _PRIMARY = handler
    _guard_root()
    if problem is not None:
        log_event("app", logging.WARNING, "log_file_unavailable", reason=problem, destination="stderr")
    return destination


def configure_logs(level: str, log_file: str | None) -> str:
    """Apply the logging setup. Idempotent. Returns ``"file"`` or ``"stderr"`` (where lines go).

    ``level`` must be one of ``LEVELS`` (settings validate it). A file that cannot be used falls back to
    stderr and reports a fixed reason code; it never raises and never stops the application starting. If the
    setup itself fails part-way, a safe stderr handler is installed instead (never a raw one).
    """
    global _PRIMARY
    try:
        return _apply(level, log_file)
    except Exception:
        try:
            _PRIMARY = None
            _ensure_primary()
            logger = get_logger()
            _remove_ours(logger)
            logger.addHandler(_PRIMARY)
            _guard_root()
        except Exception:
            pass
        return "stderr"


def elapsed_ms(start: float) -> int:
    return max(0, int((time.perf_counter() - start) * 1000))
