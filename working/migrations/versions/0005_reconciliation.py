
from __future__ import annotations
import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)
_BIGPK = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    with op.batch_alter_table("odoo_records") as batch:
        batch.add_column(sa.Column("removed_at", _TS, nullable=True))
        batch.add_column(sa.Column("removal_reason", sa.String(16), nullable=True))
        batch.create_check_constraint(op.f("ck_odoo_records_removal_reason_valid"),
                                      "removal_reason IS NULL OR removal_reason IN ('archived','out_of_scope','unknown')")
        batch.create_check_constraint(op.f("ck_odoo_records_removal_fields_together"),
                                      "(removed_at IS NULL) = (removal_reason IS NULL)")
    with op.batch_alter_table("sync_runs") as batch:
        batch.add_column(sa.Column("reconcile_status", sa.String(16), nullable=True))
        batch.add_column(sa.Column("reconcile_report", _JSON, nullable=True))
    op.create_table(
        "sync_leases",
        sa.Column("source_environment", sa.String(16), nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("token", _BIGPK, nullable=False),
        sa.Column("run_id", _BIGPK, nullable=True),
        sa.Column("expires_at", _TS, nullable=True),
        sa.CheckConstraint("source_environment IN ('TEST')", name=op.f("ck_sync_leases_source_is_test")),
        sa.PrimaryKeyConstraint("source_environment", "model", name=op.f("pk_sync_leases")),
    )


def _refuse_if_records_would_reappear() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Downgrading 0005 needs a live database connection, so that removed records can be checked.")
    removed = op.get_bind().execute(sa.text("SELECT count(*) FROM odoo_records WHERE removed_at IS NOT NULL")).scalar_one()
    if removed and context.get_x_argument(as_dictionary=True).get("allow_restore") != "yes":
        raise RuntimeError(f"Refused: {removed} removed record(s) would become visible again and their history would be "
                           f"lost. To accept that, repeat with -x allow_restore=yes.")


def downgrade() -> None:
    _refuse_if_records_would_reappear()
    op.drop_table("sync_leases")
    with op.batch_alter_table("sync_runs") as batch:
        batch.drop_column("reconcile_report")
        batch.drop_column("reconcile_status")
    with op.batch_alter_table("odoo_records") as batch:
        batch.drop_constraint(op.f("ck_odoo_records_removal_fields_together"), type_="check")
        batch.drop_constraint(op.f("ck_odoo_records_removal_reason_valid"), type_="check")
        batch.drop_column("removal_reason")
        batch.drop_column("removed_at")
