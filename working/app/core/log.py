# Centralized secure loggin system 
from __future__ import annotations
import logging
import os
import re
import stat
import sys
import time
from contextlib import contextmanager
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
    out: dict[str, str] = {}
    for key, value in fields.items():
        if key not in ALLOWED_FIELDS or value is None:
            continue
        out[key] = _clean_value(value) or "?"
    return out

def log_event(part: str, level: int, event: str, **fields: Any) -> None:
    try:
        logger = get_logger(part)
        if not logger.isEnabledFor(level):
            return
        name = event if isinstance(event, str) and _EVENT.fullmatch(event) else "invalid_event"
        logger.log(level, name, extra={"dash_event": name, "dash_fields": clean_fields(fields)})
    except Exception:
        return

def exception_type(exc: BaseException) -> str:
    name = type(exc).__name__
    return name if _SAFE_TEXT.fullmatch(name) else "Exception"

def route_template(scope: dict) -> str:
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
    def emit(self, record: logging.LogRecord) -> None:
        try:
            print(self.format(record), file=sys.stderr, flush=True)
        except Exception:
            return

    def handleError(self, record: logging.LogRecord) -> None:  # never print "--- Logging error ---"
        return

class _SafeRotatingFileHandler(RotatingFileHandler):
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
    for handler in list(logger.handlers):
        if not getattr(handler, _MARKER, False):
            logger.removeHandler(handler)

class _Forwarder(logging.Handler):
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
    root = logging.getLogger()
    _remove_ours(root)
    _detach_foreign(root)
    root.addHandler(_forwarder())
    root.setLevel(logging.WARNING)

def protect_uvicorn_loggers() -> None:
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

# The log of a normal start: everything the terminal shows is also kept in a file, for the next time something went wrong.
LOG_FOLDER, LOG_NAME = "logs", "backend.log"
HIDDEN = "[hidden]"

class _TerminalLog(_SafeRotatingFileHandler):
    terminator = ""                         # the text brings its own line ends

    _in_line = False

    def shouldRollover(self, record: logging.LogRecord) -> bool:      # noqa: N802 - never in the middle of a line
        in_line, self._in_line = self._in_line, not record.msg.endswith("\n")
        return not in_line and bool(super().shouldRollover(record))

class _Copy:
    # Writes to the terminal and to the file. The secrets of this process are never written to either.
    def __init__(self, stream: Any, handler: logging.Handler, hide: list[str]):
        self._stream, self._handler, self._hide = stream, handler, hide

    def write(self, text: str) -> int:
        shown = text
        for secret in self._hide:
            shown = shown.replace(secret, HIDDEN)
        if shown:
            self._handler.handle(logging.LogRecord("terminal", logging.INFO, "", 0, shown, None, None))
        try:
            print(shown, end="", file=self._stream)
        except OSError:                     # the terminal is closed: the file still gets every line
            pass
        return len(text)

    def flush(self) -> None:
        try:
            self._stream.flush()
        except OSError:
            pass

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)

def _numbered(name: str) -> str:            # backend.log.1 -> backend.1.log, which the *.log line of .gitignore also covers
    base, ending, number = name.rsplit(".", 2)
    return f"{base}.{number}.{ending}"

@contextmanager
def kept_log(project: str, hide: list[str]):
    # PROJECT/logs/backend.log, readable by its owner only, at most five files. Gives its path, or None when it cannot be written.
    folder = os.path.join(project, LOG_FOLDER)
    path = os.path.join(folder, LOG_NAME)
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        if os.path.islink(folder) or _check_log_file(path) is not None:
            raise OSError
        handler = _TerminalLog(path, maxBytes=MAX_LOG_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8")
    except OSError:
        yield None
        return
    handler.namer = _numbered
    out, err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = _Copy(out, handler, hide), _Copy(err, handler, hide)
    try:
        yield path
    finally:
        sys.stdout, sys.stderr = out, err
        handler.close()
