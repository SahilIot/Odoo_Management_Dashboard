"""Dashboard-side Ready tracking of Odoo receipts (stock.picking).

Odoo does not expose when a receipt became Ready (see the Ready-transition investigation), so the dashboard records what it OBSERVES
during successful synchronisations. ``ready_since`` is therefore the dashboard-observed time, never a verified Odoo transition time.

One row per (source environment, Odoo picking id). All timestamps are UTC.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import BigIntPK, UtcDateTime

READY_STATE = "assigned"
ORIGIN_TRANSITION = "observed_transition"   # the dashboard saw the receipt in another state, then saw it Ready
ORIGIN_BASELINE = "baseline"                # first seen already Ready: the real Ready time is unknown


class PickingReadyTracking(Base):
    __tablename__ = "picking_ready_tracking"
    source_environment: Mapped[str] = mapped_column(String(16), primary_key=True)
    picking_id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=False)
    operation_type: Mapped[str] = mapped_column(String(128), nullable=False)
    last_state: Mapped[str] = mapped_column(String(16), nullable=False)
    # The start of the CURRENT Ready period (null while the receipt is not Ready) and how it was established.
    ready_since: Mapped[datetime | None] = mapped_column(UtcDateTime)
    ready_origin: Mapped[str | None] = mapped_column(String(24))
    first_observed_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    last_observed_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    __table_args__ = (
        CheckConstraint("source_environment IN ('TEST')", name="source_is_test"),
        CheckConstraint("(last_state = 'assigned') = (ready_since IS NOT NULL)", name="ready_since_matches_state"),
        CheckConstraint("(ready_since IS NULL) = (ready_origin IS NULL)", name="origin_matches_ready_since"),
        CheckConstraint("ready_origin IS NULL OR ready_origin IN ('observed_transition','baseline')", name="origin_valid"),
        Index("ix_picking_ready_tracking_ready", "source_environment", "last_state", "ready_since"),
    )
