"""Dashboard-observed Ready tracking of Odoo receipts.

Revision ID: 0003
Revises: 0002

Adds one table, ``picking_ready_tracking``. Nothing is inserted by the migration; rows appear only after a successful stock.picking
synchronisation. Reviewed, not executed.
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)
_BIGPK = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "picking_ready_tracking",
        sa.Column("source_environment", sa.String(16), nullable=False),
        sa.Column("picking_id", _BIGPK, autoincrement=False, nullable=False),
        sa.Column("operation_type", sa.String(128), nullable=False),
        sa.Column("last_state", sa.String(16), nullable=False),
        sa.Column("ready_since", _TS),
        sa.Column("ready_origin", sa.String(24)),
        sa.Column("first_observed_at", _TS, nullable=False),
        sa.Column("last_observed_at", _TS, nullable=False),
        sa.CheckConstraint("source_environment IN ('TEST')", name="ck_picking_ready_tracking_source_is_test"),
        sa.CheckConstraint("(last_state = 'assigned') = (ready_since IS NOT NULL)",
                           name="ck_picking_ready_tracking_ready_since_matches_state"),
        sa.CheckConstraint("(ready_since IS NULL) = (ready_origin IS NULL)",
                           name="ck_picking_ready_tracking_origin_matches_ready_since"),
        sa.CheckConstraint("ready_origin IS NULL OR ready_origin IN ('observed_transition','baseline')",
                           name="ck_picking_ready_tracking_origin_valid"),
        sa.PrimaryKeyConstraint("source_environment", "picking_id", name="pk_picking_ready_tracking"),
    )
    op.create_index("ix_picking_ready_tracking_ready", "picking_ready_tracking", ["source_environment", "last_state", "ready_since"])


def downgrade() -> None:
    op.drop_index("ix_picking_ready_tracking_ready", table_name="picking_ready_tracking")
    op.drop_table("picking_ready_tracking")
