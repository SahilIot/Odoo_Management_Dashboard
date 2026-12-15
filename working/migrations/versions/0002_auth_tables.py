"""Authentication tables: departments (seeded), users, revoked_tokens, audit_logs.

Revision ID: 0002
Revises: 0001

Reviewed, not executed. The five department rows are inserted here so foreign keys can be satisfied;
no user (and no administrator) is created by any migration.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)
_BIGPK = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
_DEPARTMENTS = (("PURCHASE", "Purchase"), ("PROJECT", "Project"), ("MAINTENANCE", "Maintenance"),
                ("QUALITY", "Quality"), ("HELPDESK", "Helpdesk"))


def upgrade() -> None:
    departments = op.create_table(
        "departments",
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.CheckConstraint("code IN ('PURCHASE', 'PROJECT', 'MAINTENANCE', 'QUALITY', 'HELPDESK')",
                           name="ck_departments_code_valid"),
        sa.PrimaryKeyConstraint("code", name="pk_departments"),
    )
    op.bulk_insert(departments, [{"code": c, "name": n} for c, n in _DEPARTMENTS])

    op.create_table(
        "users",
        sa.Column("id", _BIGPK, autoincrement=True, nullable=False),
        sa.Column("username", sa.String(64), nullable=False),
        sa.Column("email", sa.String(254)),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("department_code", sa.String(32)),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("failed_login_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("locked_until", _TS),
        sa.Column("last_login_at", _TS),
        sa.Column("token_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.CheckConstraint("username = lower(username) AND length(username) >= 3", name="ck_users_username_normalized"),
        sa.CheckConstraint("email IS NULL OR email = lower(email)", name="ck_users_email_normalized"),
        sa.CheckConstraint("role IN ('administrator', 'management', 'department_user')", name="ck_users_role_valid"),
        sa.CheckConstraint("(role = 'department_user' AND department_code IS NOT NULL) OR "
                           "(role <> 'department_user' AND department_code IS NULL)",
                           name="ck_users_department_matches_role"),
        sa.CheckConstraint("failed_login_count >= 0 AND token_version >= 0", name="ck_users_counters_nonnegative"),
        sa.ForeignKeyConstraint(["department_code"], ["departments.code"], name="fk_users_department_code_departments"),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("username", name="uq_users_username"),
        sa.UniqueConstraint("email", name="uq_users_email"),
    )

    op.create_table(
        "revoked_tokens",
        sa.Column("jti", sa.String(64), nullable=False),
        sa.Column("user_id", _BIGPK, nullable=False),
        sa.Column("expires_at", _TS, nullable=False),
        sa.Column("revoked_at", _TS, nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_revoked_tokens_user_id_users"),
        sa.PrimaryKeyConstraint("jti", name="pk_revoked_tokens"),
    )
    op.create_index("ix_revoked_tokens_expires_at", "revoked_tokens", ["expires_at"])

    op.create_table(
        "audit_logs",
        sa.Column("id", _BIGPK, autoincrement=True, nullable=False),
        sa.Column("occurred_at", _TS, nullable=False),
        sa.Column("event_type", sa.String(48), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("actor_user_id", _BIGPK),
        sa.Column("target_user_id", _BIGPK),
        sa.Column("detail", _JSON),
        sa.CheckConstraint("outcome IN ('success', 'failure', 'denied')", name="ck_audit_logs_outcome_valid"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], name="fk_audit_logs_actor_user_id_users"),
        sa.ForeignKeyConstraint(["target_user_id"], ["users.id"], name="fk_audit_logs_target_user_id_users"),
        sa.PrimaryKeyConstraint("id", name="pk_audit_logs"),
    )
    op.create_index("ix_audit_logs_occurred_at", "audit_logs", ["occurred_at"])
    op.create_index("ix_audit_logs_event_type", "audit_logs", ["event_type"])


def downgrade() -> None:
    op.drop_table("audit_logs")
    op.drop_table("revoked_tokens")
    op.drop_table("users")
    op.drop_table("departments")
