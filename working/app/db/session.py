
from __future__ import annotations
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker
from app.core.settings import POSTGRES_SCHEME

DEFAULT_CONNECT_TIMEOUT_SECONDS = 5
DEFAULT_STATEMENT_TIMEOUT_MS = 5000

class DatabaseConfigurationError(Exception):
    """The database address is not a PostgreSQL address. The message never contains the address."""
    
def make_engine(database_url: str, *, connect_timeout: int = DEFAULT_CONNECT_TIMEOUT_SECONDS,
                statement_timeout_ms: int = DEFAULT_STATEMENT_TIMEOUT_MS) -> Engine:
    if not isinstance(database_url, str) or not database_url.startswith(POSTGRES_SCHEME + "://"):
        raise DatabaseConfigurationError(
            f"The dashboard database must be PostgreSQL ({POSTGRES_SCHEME}://...). No other database is supported "
            f"and there is no fallback.")
    return create_engine(
        database_url,
        pool_pre_ping=True,
        pool_size=3,
        max_overflow=2,
        pool_timeout=5,
        connect_args={"connect_timeout": int(connect_timeout),
                      "options": f"-c statement_timeout={int(statement_timeout_ms)}"},
        hide_parameters=True,
    )

def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)