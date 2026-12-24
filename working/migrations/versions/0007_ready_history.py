"""Ready times taken from the source system's status history.

Allows the origin 'source_history' and records which source messages were used (ids only).
Existing rows are not changed: baseline and observed_transition records stay as they are."""
from __future__ import annotations
import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

_TABLE = "picking_ready_tracking"
_BIGINT = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
_CHECK = "ck_picking_ready_tracking_origin_valid"


def _replace_origin_check(batch, origins: str) -> None:
    batch.drop_constraint(_CHECK, type_="check")
    batch.create_check_constraint(_CHECK, f"ready_origin IS NULL OR ready_origin IN ({origins})")


def upgrade() -> None:
    with op.batch_alter_table(_TABLE) as batch:
        batch.add_column(sa.Column("history_message_id", _BIGINT, nullable=True))
        batch.add_column(sa.Column("history_checked_message_id", _BIGINT, nullable=True))
        _replace_origin_check(batch, "'observed_transition','baseline','source_history'")


def downgrade() -> None:
    # A source_history time is a true "Ready on or before" bound, which is exactly what 'baseline' means.
    op.execute("UPDATE picking_ready_tracking SET ready_origin = 'baseline' WHERE ready_origin = 'source_history'")
    with op.batch_alter_table(_TABLE) as batch:
        _replace_origin_check(batch, "'observed_transition','baseline'")
        batch.drop_column("history_checked_message_id")
        batch.drop_column("history_message_id")
