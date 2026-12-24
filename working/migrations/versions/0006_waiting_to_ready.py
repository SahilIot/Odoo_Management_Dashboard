
from __future__ import annotations
import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

def upgrade() -> None:
    with op.batch_alter_table("picking_ready_tracking") as batch:
        batch.add_column(sa.Column("waiting_since", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("ready_from_state", sa.String(16), nullable=True))

def downgrade() -> None:
    with op.batch_alter_table("picking_ready_tracking") as batch:
        batch.drop_column("ready_from_state")
        batch.drop_column("waiting_since")
