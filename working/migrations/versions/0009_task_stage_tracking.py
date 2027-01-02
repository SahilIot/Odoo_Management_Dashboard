from __future__ import annotations
import sqlalchemy as sa
from alembic import op

# Adds ONE empty table and one index. No existing table, row or constraint is touched.
# source_environment follows the rule of every other table with Odoo data: the dashboard knows one source, TEST (SOURCE_ENVIRONMENTS in app/models/sync.py).
revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

_TABLE = "task_stage_tracking"
_INDEX = "ix_task_stage_tracking_entry"
_TS = sa.DateTime(timezone=True)
_BIGINT = sa.BigInteger().with_variant(sa.Integer(), "sqlite")

def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("source_environment", sa.String(16), nullable=False),
        sa.Column("task_id", _BIGINT, autoincrement=False, nullable=False),
        sa.Column("stage_id", _BIGINT, nullable=False),
        sa.Column("stage_entry_at", _TS, nullable=True),
        sa.Column("entry_origin", sa.String(16), nullable=False),
        sa.Column("unavailable_reason", sa.String(24), nullable=True),
        sa.Column("earlier_seconds", _BIGINT, nullable=True),
        sa.Column("last_stage_update_at", _TS, nullable=True),
        sa.Column("history_message_id", _BIGINT, nullable=True),
        sa.Column("history_checked_message_id", _BIGINT, nullable=True),
        sa.Column("first_observed_at", _TS, nullable=False),
        sa.Column("last_observed_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("source_environment", "task_id", name="pk_task_stage_tracking"),
        sa.CheckConstraint("source_environment IN ('TEST')", name="source_is_test"),
        sa.CheckConstraint("entry_origin IN ('created','stage_change','source_history','unavailable')", name="entry_origin_valid"),
        sa.CheckConstraint("(stage_entry_at IS NULL) = (entry_origin = 'unavailable')", name="entry_matches_origin"),
        sa.CheckConstraint("(unavailable_reason IS NOT NULL) = (entry_origin = 'unavailable')", name="reason_matches_origin"),
        sa.CheckConstraint("unavailable_reason IS NULL OR unavailable_reason IN ('not_checked','not_readable','inconsistent','missing_data')",
                           name="reason_valid"),
        sa.CheckConstraint("(history_message_id IS NOT NULL) = (entry_origin = 'source_history')", name="message_matches_origin"),
        sa.CheckConstraint("earlier_seconds IS NULL OR earlier_seconds >= 0", name="earlier_seconds_valid"),
    )
    op.create_index(_INDEX, _TABLE, ["source_environment", "stage_entry_at"])

def downgrade() -> None:
    op.drop_index(_INDEX, table_name=_TABLE)
    op.drop_table(_TABLE)
