
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)
_BIGPK = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "alert_stage_tracking",
        sa.Column("source_environment", sa.String(16), nullable=False),
        sa.Column("alert_id", _BIGPK, autoincrement=False, nullable=False),
        sa.Column("stage_id", _BIGPK, nullable=False),
        sa.Column("stage_name", sa.String(128), nullable=False),
        sa.Column("stage_entry_at", _TS, nullable=False),
        sa.Column("entry_origin", sa.String(24), nullable=False),
        sa.Column("stage_seconds", sa.Float(), nullable=False),
        sa.Column("status_json", _JSON, nullable=False),
        sa.Column("first_observed_at", _TS, nullable=False),
        sa.Column("last_observed_at", _TS, nullable=False),
        sa.CheckConstraint("source_environment IN ('TEST')", name="ck_alert_stage_tracking_source_is_test"),
        sa.CheckConstraint("entry_origin IN ('source_status_time','observed_change')", name="ck_alert_stage_tracking_entry_origin_valid"),
        sa.CheckConstraint("stage_seconds >= 0", name="ck_alert_stage_tracking_stage_seconds_not_negative"),
        sa.PrimaryKeyConstraint("source_environment", "alert_id", name="pk_alert_stage_tracking"),
    )
    op.create_index("ix_alert_stage_tracking_entry", "alert_stage_tracking", ["source_environment", "stage_entry_at"])


def downgrade() -> None:
    op.drop_index("ix_alert_stage_tracking_entry", table_name="alert_stage_tracking")
    op.drop_table("alert_stage_tracking")
