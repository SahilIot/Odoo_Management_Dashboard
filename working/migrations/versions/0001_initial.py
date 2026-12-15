"""Initial dashboard schema: sync bookkeeping and cached Odoo records.

Revision ID: 0001
Revises:
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)
_BIGPK = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "sync_runs",
        sa.Column("id", _BIGPK, autoincrement=True, nullable=False),
        sa.Column("source_environment", sa.String(16), nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("started_at", _TS, nullable=False),
        sa.Column("finished_at", _TS),
        sa.Column("pages_fetched", sa.Integer(), nullable=False),
        sa.Column("records_seen", sa.Integer(), nullable=False),
        sa.Column("records_inserted", sa.Integer(), nullable=False),
        sa.Column("records_updated", sa.Integer(), nullable=False),
        sa.Column("error_code", sa.String(64)),
        sa.Column("error_message", sa.Text()),
        sa.CheckConstraint("source_environment IN ('TEST')", name="ck_sync_runs_source_is_test"),
        sa.CheckConstraint("mode IN ('full','incremental')", name="ck_sync_runs_mode_valid"),
        sa.CheckConstraint("status IN ('running','success','partial','failed')", name="ck_sync_runs_status_valid"),
        sa.PrimaryKeyConstraint("id", name="pk_sync_runs"),
    )
    op.create_index("uq_sync_runs_one_running", "sync_runs", ["source_environment", "model"], unique=True,
                    postgresql_where=sa.text("status = 'running'"), sqlite_where=sa.text("status = 'running'"))
    op.create_index("ix_sync_runs_model_started", "sync_runs", ["source_environment", "model", "started_at"])

    op.create_table(
        "sync_state",
        sa.Column("source_environment", sa.String(16), nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("last_success_at", _TS),
        sa.Column("last_attempt_at", _TS),
        sa.Column("last_error_code", sa.String(64)),
        sa.Column("watermark_write_date", sa.String(32)),
        sa.Column("watermark_id", _BIGPK),
        sa.CheckConstraint("source_environment IN ('TEST')", name="ck_sync_state_source_is_test"),
        sa.PrimaryKeyConstraint("source_environment", "model", name="pk_sync_state"),
    )

    op.create_table(
        "odoo_field_catalog",
        sa.Column("id", _BIGPK, autoincrement=True, nullable=False),
        sa.Column("source_environment", sa.String(16), nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("field_name", sa.String(128), nullable=False),
        sa.Column("field_type", sa.String(32), nullable=False),
        sa.Column("label", sa.String(256)),
        sa.Column("relation", sa.String(64)),
        sa.Column("stored", sa.Boolean()),
        sa.Column("discovered_at", _TS, nullable=False),
        sa.CheckConstraint("source_environment IN ('TEST')", name="ck_odoo_field_catalog_source_is_test"),
        sa.PrimaryKeyConstraint("id", name="pk_odoo_field_catalog"),
        sa.UniqueConstraint("source_environment", "model", "field_name", name="uq_odoo_field_catalog_field"),
    )

    op.create_table(
        "odoo_records",
        sa.Column("id", _BIGPK, autoincrement=True, nullable=False),
        sa.Column("source_environment", sa.String(16), nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("odoo_id", _BIGPK, nullable=False),
        sa.Column("data", _JSON, nullable=False),
        sa.Column("odoo_write_date", sa.String(32)),
        sa.Column("first_seen_at", _TS, nullable=False),
        sa.Column("last_synced_at", _TS, nullable=False),
        sa.Column("last_run_id", _BIGPK),
        sa.CheckConstraint("source_environment IN ('TEST')", name="ck_odoo_records_source_is_test"),
        sa.ForeignKeyConstraint(["last_run_id"], ["sync_runs.id"], name="fk_odoo_records_last_run_id_sync_runs"),
        sa.PrimaryKeyConstraint("id", name="pk_odoo_records"),
        sa.UniqueConstraint("source_environment", "model", "odoo_id", name="uq_odoo_records_external_id"),
    )
    op.create_index("ix_odoo_records_model_write", "odoo_records",
                    ["source_environment", "model", "odoo_write_date"])


def downgrade() -> None:
    op.drop_table("odoo_records")
    op.drop_table("odoo_field_catalog")
    op.drop_table("sync_state")
    op.drop_table("sync_runs")
