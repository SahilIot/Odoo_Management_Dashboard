"""Alembic environment. Reads no environment variables and no .env file.

The database address is supplied explicitly with ``-x dburl=...`` and only PostgreSQL is accepted.
``-x dialect=postgresql`` with ``--sql`` produces SQL offline without any connection.
"""
from alembic import context
from sqlalchemy import create_engine, pool

import app.models.auth  # noqa: F401  (registers the tables)
import app.models.sync  # noqa: F401
import app.models.tracking  # noqa: F401
from app.db.base import Base

target_metadata = Base.metadata
_xargs = context.get_x_argument(as_dictionary=True)
_url = _xargs.get("dburl")
_PG = "postgresql+psycopg://"


def run_migrations_offline() -> None:
    if _xargs.get("dialect", "postgresql") != "postgresql":
        raise SystemExit("Only the PostgreSQL dialect is supported.")
    context.configure(url=_PG, target_metadata=target_metadata, literal_binds=True, dialect_name="postgresql")
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    if not _url or not _url.startswith(_PG):
        raise SystemExit("Pass a PostgreSQL address with -x dburl=postgresql+psycopg://... (no fallback).")
    engine = create_engine(_url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
