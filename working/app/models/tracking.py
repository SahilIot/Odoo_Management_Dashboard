
from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import BigIntPK, JsonDocument, UtcDateTime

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


ORIGIN_SOURCE_STATUS_TIME = "source_status_time"   # first seen in this stage: the time comes from Odoo's own "Status time" (cumulative per stage)
ORIGIN_OBSERVED_CHANGE = "observed_change"     # the dashboard saw the alert move into this stage: the time is exact for this stay


class AlertStageTracking(Base):
    """Where each Incoming QC NEM quality alert is NOW and since when (dashboard-side, UTC).

    ``stage_entry_at`` is when the alert entered its CURRENT stage. ``status_json`` and ``stage_seconds`` keep Odoo's "Status time" as
    read at the last observation, so a later stage change can be measured as an exact stay, even for a stage the alert visited before.
    """
    __tablename__ = "alert_stage_tracking"
    source_environment: Mapped[str] = mapped_column(String(16), primary_key=True)
    alert_id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=False)
    stage_id: Mapped[int] = mapped_column(BigIntPK, nullable=False)
    stage_name: Mapped[str] = mapped_column(String(128), nullable=False)
    stage_entry_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    entry_origin: Mapped[str] = mapped_column(String(24), nullable=False)
    stage_seconds: Mapped[float] = mapped_column(nullable=False)
    status_json: Mapped[dict] = mapped_column(JsonDocument, nullable=False)
    first_observed_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    last_observed_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    __table_args__ = (
        CheckConstraint("source_environment IN ('TEST')", name="source_is_test"),
        CheckConstraint("entry_origin IN ('source_status_time','observed_change')", name="entry_origin_valid"),
        CheckConstraint("stage_seconds >= 0", name="stage_seconds_not_negative"),
        Index("ix_alert_stage_tracking_entry", "source_environment", "stage_entry_at"),
    )
