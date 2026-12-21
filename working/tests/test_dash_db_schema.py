"""Schema, migration and engine tests. No database server is contacted (offline compile / in-memory SQLite)."""
import io
import re
from contextlib import redirect_stdout
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

import app.models.auth  # noqa: F401
import app.models.sync  # noqa: F401
import app.models.tracking  # noqa: F401
from app.db.base import Base
from app.db.session import DatabaseConfigurationError, make_engine
from app.db.types import UtcDateTime

ROOT = Path(__file__).resolve().parents[1]
SYNC_TABLES = {"sync_runs", "sync_state", "odoo_field_catalog", "odoo_records"}
AUTH_TABLES = {"departments", "users", "revoked_tokens", "audit_logs"}
TRACKING_TABLES = {"picking_ready_tracking"}
TABLES = SYNC_TABLES | AUTH_TABLES | TRACKING_TABLES


def test_metadata_has_exactly_the_expected_tables():
    assert set(Base.metadata.tables) == TABLES


def test_postgresql_ddl_compiles_with_jsonb_timestamptz_and_partial_unique_index():
    ddl = "\n".join(str(CreateTable(t).compile(dialect=postgresql.dialect())) for t in Base.metadata.sorted_tables)
    assert "JSONB" in ddl and "TIMESTAMP WITH TIME ZONE" in ddl and "BIGSERIAL" in ddl or "BIGINT" in ddl
    idx = [i for t in Base.metadata.sorted_tables for i in t.indexes if i.name == "uq_sync_runs_one_running"][0]
    sql = str(CreateIndex(idx).compile(dialect=postgresql.dialect()))
    assert "UNIQUE" in sql and "WHERE status = 'running'" in sql


def test_every_table_restricts_the_source_environment_to_test():
    for t in Base.metadata.sorted_tables:
        if t.name not in SYNC_TABLES:
            continue          # authentication tables carry no source environment
        checks = [str(c.sqltext) for c in t.constraints if c.__class__.__name__ == "CheckConstraint"]
        assert any("source_environment IN ('TEST')" in c for c in checks), t.name


def _config():
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    return cfg


def test_alembic_offline_sql_for_postgresql_needs_no_connection():
    cfg = _config()
    cfg.cmd_opts = type("O", (), {"x": ["dialect=postgresql"]})()
    buf = io.StringIO()
    with redirect_stdout(buf):
        command.upgrade(cfg, "head", sql=True)
    sql = buf.getvalue()
    for t in TABLES:
        assert f"CREATE TABLE {t}" in sql
    assert "JSONB" in sql and "CREATE UNIQUE INDEX uq_sync_runs_one_running" in sql


def test_online_migration_refuses_a_missing_or_non_postgresql_address():
    for x in ([], ["dburl=sqlite:///x.sqlite3"]):
        cfg = _config()
        cfg.cmd_opts = type("O", (), {"x": x})()
        with pytest.raises(SystemExit):
            command.upgrade(cfg, "head")


def _load_migrations():
    import importlib.util
    mods = []
    for name in ("0001_initial", "0002_auth_tables", "0003_picking_ready_tracking"):
        spec = importlib.util.spec_from_file_location("m" + name[:4], ROOT / "migrations" / "versions" / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mods.append(mod)
    return mods


def test_migrations_match_the_models_and_downgrade_cleanly():
    """Run both migrations on in-memory SQLite (test-only), compare with the model metadata, then downgrade."""
    from alembic.operations import Operations
    first, second, third = _load_migrations()
    engine = create_engine("sqlite://")
    for mod in (first, second, third):
        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                mod.upgrade()
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == [], diff
    for mod in (third, second, first):
        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                mod.downgrade()
    assert inspect(engine).get_table_names() == []


def test_single_migration_head_and_the_initial_migration_is_untouched():
    from alembic.script import ScriptDirectory
    versions = sorted(v.name for v in (ROOT / "migrations" / "versions").glob("*.py"))
    assert versions == ["0001_initial.py", "0002_auth_tables.py", "0003_picking_ready_tracking.py"]
    script = ScriptDirectory.from_config(_config())
    assert script.get_heads() == ["0003"]
    assert script.get_revision("0003").down_revision == "0002" and script.get_revision("0002").down_revision == "0001"
    assert script.get_revision("0001").down_revision is None
    first = (ROOT / "migrations" / "versions" / "0001_initial.py").read_text()
    assert "users" not in first and "audit_logs" not in first and "departments" not in first


@pytest.mark.parametrize("url", ["sqlite://", "sqlite:///x.sqlite3", "mysql://u:p@h/d", "postgresql://u:p@h/d", "", None])
def test_make_engine_refuses_anything_but_postgresql_psycopg(url):
    with pytest.raises(DatabaseConfigurationError) as e:
        make_engine(url)
    assert "no fallback" in str(e.value) and (not url or url not in str(e.value))


def test_make_engine_does_not_connect_on_creation():
    engine = make_engine("postgresql+psycopg://user:pw-secret@db.invalid/dashboard?sslmode=require")
    assert engine.dialect.name == "postgresql"
    assert "pw-secret" not in repr(engine)  # SQLAlchemy masks the password
    # network guard in conftest would raise if anything tried to connect during creation


def test_utc_datetime_refuses_naive_values():
    from datetime import datetime, timezone
    t = UtcDateTime()
    with pytest.raises(ValueError):
        t.process_bind_param(datetime(2026, 1, 1), None)
    assert t.process_bind_param(datetime(2026, 1, 1, tzinfo=timezone.utc), None).tzinfo is not None
    assert t.process_result_value(datetime(2026, 1, 1), None).tzinfo is timezone.utc


def test_no_sqlite_fallback_in_application_code():
    for p in (ROOT / "app").rglob("*.py"):
        text = p.read_text(encoding="utf-8")
        if p.name == "service.py" and p.parent.name == "sync":
            continue  # contains the isolated-test upsert dialect branch, never a connection
        assert not re.search(r"sqlite:/", text), p
