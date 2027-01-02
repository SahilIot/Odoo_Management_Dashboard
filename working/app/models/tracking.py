
from __future__ import annotations
from datetime import datetime
from sqlalchemy import CheckConstraint, Index, String
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base
from app.db.types import BigIntPK, JsonDocument, UtcDateTime

READY_STATE = "assigned"
WAITING_STATES = ("confirmed", "waiting")   # "Waiting" and "Waiting Another Operation"
ORIGIN_TRANSITION = "observed_transition"   # the dashboard saw the receipt in another state, then saw it Ready
ORIGIN_BASELINE = "baseline"                # first seen already Ready: the real Ready time is unknown
ORIGIN_SOURCE_HISTORY = "source_history"    # the source system's own status history shows the Waiting -> Ready change and its time

# PO receipt Ready-state tracking.
class PickingReadyTracking(Base):
    __tablename__ = "picking_ready_tracking"
    source_environment: Mapped[str] = mapped_column(String(16), primary_key=True)
    picking_id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=False)
    operation_type: Mapped[str] = mapped_column(String(128), nullable=False)
    last_state: Mapped[str] = mapped_column(String(16), nullable=False)
    ready_since: Mapped[datetime | None] = mapped_column(UtcDateTime)
    ready_origin: Mapped[str | None] = mapped_column(String(24))
    waiting_since: Mapped[datetime | None] = mapped_column(UtcDateTime)
    ready_from_state: Mapped[str | None] = mapped_column(String(16))
    first_observed_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    last_observed_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    # Ids of source messages only (never any message text): the one that proves ready_since, and the newest one already examined.
    history_message_id: Mapped[int | None] = mapped_column(BigIntPK)
    history_checked_message_id: Mapped[int | None] = mapped_column(BigIntPK)
    __table_args__ = (
        CheckConstraint("source_environment IN ('TEST')", name="source_is_test"),
        CheckConstraint("(last_state = 'assigned') = (ready_since IS NOT NULL)", name="ready_since_matches_state"),
        CheckConstraint("(ready_since IS NULL) = (ready_origin IS NULL)", name="origin_matches_ready_since"),
        CheckConstraint("ready_origin IS NULL OR ready_origin IN ('observed_transition','baseline','source_history')", name="origin_valid"),
        Index("ix_picking_ready_tracking_ready", "source_environment", "last_state", "ready_since"),
    )

ORIGIN_SOURCE_STATUS_TIME = "source_status_time"   # first seen in this stage: the time comes from Odoo's own "Status time" (cumulative per stage)
ORIGIN_OBSERVED_CHANGE = "observed_change"     # the dashboard saw the alert move into this stage: the time is exact for this stay

# Incoming Quality alert stage tracking.
class AlertStageTracking(Base):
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

ENTRY_CREATED, ENTRY_STAGE_CHANGE, ENTRY_HISTORY, ENTRY_UNAVAILABLE = "created", "stage_change", "source_history", "unavailable"

# When each pending project task entered its current stage. One row per task; it can always be worked out again from Odoo.
class TaskStageTracking(Base):
    __tablename__ = "task_stage_tracking"
    source_environment: Mapped[str] = mapped_column(String(16), primary_key=True)
    task_id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=False)
    stage_id: Mapped[int] = mapped_column(BigIntPK, nullable=False)
    stage_entry_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    entry_origin: Mapped[str] = mapped_column(String(16), nullable=False)
    unavailable_reason: Mapped[str | None] = mapped_column(String(24))
    earlier_seconds: Mapped[int | None] = mapped_column(BigIntPK)         # time spent in all other stages: unchanged as long as the task has not left this one
    last_stage_update_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    history_message_id: Mapped[int | None] = mapped_column(BigIntPK)
    history_checked_message_id: Mapped[int | None] = mapped_column(BigIntPK)
    first_observed_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    last_observed_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    __table_args__ = (
        CheckConstraint("source_environment IN ('TEST')", name="source_is_test"),
        CheckConstraint("entry_origin IN ('created','stage_change','source_history','unavailable')", name="entry_origin_valid"),
        CheckConstraint("(stage_entry_at IS NULL) = (entry_origin = 'unavailable')", name="entry_matches_origin"),
        CheckConstraint("(unavailable_reason IS NOT NULL) = (entry_origin = 'unavailable')", name="reason_matches_origin"),
        CheckConstraint("unavailable_reason IS NULL OR unavailable_reason IN ('not_checked','not_readable','inconsistent','missing_data')", name="reason_valid"),
        CheckConstraint("(history_message_id IS NOT NULL) = (entry_origin = 'source_history')", name="message_matches_origin"),
        CheckConstraint("earlier_seconds IS NULL OR earlier_seconds >= 0", name="earlier_seconds_valid"),
        Index("ix_task_stage_tracking_entry", "source_environment", "stage_entry_at"),
    )
