# What the launcher checks and prepares before the service starts: one backend only, and a database that answers.
from __future__ import annotations
import http.client
import json
import os
import signal
from collections.abc import Callable
from contextlib import contextmanager
from app.config import BIND_HOST
from app.core.settings import DashboardSettings

OURS, OTHER = "ours", "other"
OPTIONAL_TABLES = frozenset({"task_stage_tracking"})      # migration 0009: without it only Project Stage Aging is missing

# one backend only
def who_answers(port: int, timeout: float = 2.0) -> str | None:
    # This backend, another program, or nobody. Only this computer is asked.
    connection = http.client.HTTPConnection(BIND_HOST, port, timeout=timeout)
    try:
        connection.request("GET", "/health")
        answer = connection.getresponse()
        return OURS if answer.status == 200 and json.loads(answer.read(200)) == {"status": "ok"} else OTHER
    except ConnectionRefusedError:
        return None
    except (OSError, http.client.HTTPException, ValueError):
        return OTHER
    finally:
        connection.close()

@contextmanager
def only_one(project: str):
    # True while this process is the only backend of the project. The lock is on the folder itself: no file is made, and the system frees it
    # whatever ends the process.
    if os.name != "posix":
        yield True
        return
    import fcntl
    handle = os.open(project, os.O_RDONLY | os.O_CLOEXEC)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(handle)

# the database
def database_problem(settings: DashboardSettings, engine_factory: Callable | None = None) -> str | None:
    # Why the dashboard could not work with this database, or None. It only looks: nothing is created or changed.
    from sqlalchemy import inspect
    from sqlalchemy.exc import SQLAlchemyError
    import app.models.auth  # noqa: F401  (these three register the tables)
    import app.models.sync  # noqa: F401
    import app.models.tracking  # noqa: F401
    from app.db.base import Base
    from app.db.session import make_engine

    engine = (engine_factory or make_engine)(settings.require_database_url())
    try:
        present = set(inspect(engine).get_table_names())
    except SQLAlchemyError as exc:
        return (f"The database did not accept the connection ({type(exc).__name__}). Is PostgreSQL running (systemctl status postgresql), and are the "
                "user, the database name and the password in ~/.pgpass right?")
    finally:
        engine.dispose()
    missing = sorted(set(Base.metadata.tables) - present - OPTIONAL_TABLES)
    return f"The database is not up to date: {len(missing)} table(s) are missing ({', '.join(missing[:3])}). Run the database migrations first." if missing else None

# the end
def closing_the_terminal_stops_cleanly() -> None:
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, lambda *_: os.kill(os.getpid(), signal.SIGTERM))
