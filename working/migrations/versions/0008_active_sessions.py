from __future__ import annotations
import sqlalchemy as sa
from alembic import op

# Adds ONE empty table and one index. No existing table, row or constraint is touched.
revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

_TABLE = "active_sessions"
_INDEX = "ix_active_sessions_last_heartbeat_at"
_BIGINT = sa.BigInteger().with_variant(sa.Integer(), "sqlite")

def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("jti", sa.String(64), nullable=False),
        sa.Column("user_id", _BIGINT, nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("refresh_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("jti", name="pk_active_sessions"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_active_sessions_user_id_users"),
    )
    op.create_index(_INDEX, _TABLE, ["last_heartbeat_at"])

def downgrade() -> None:
    op.drop_index(_INDEX, table_name=_TABLE)
    op.drop_table(_TABLE)
