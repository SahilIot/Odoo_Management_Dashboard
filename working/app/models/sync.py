# Odoo Sync Db models.
from __future__ import annotations
from datetime import datetime
from sqlalchemy import (CheckConstraint, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text)
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base
from app.db.types import BigIntPK, JsonDocument, UtcDateTime

SOURCE_TEST = "TEST"
SOURCE_ENVIRONMENTS = (SOURCE_TEST,)
MODE_FULL, MODE_INCREMENTAL = "full", "incremental"
STATUS_RUNNING, STATUS_SUCCESS, STATUS_PARTIAL, STATUS_FAILED = "running", "success", "partial", "failed"
# Why a cached record was taken off the dashboard. "unknown" is only ever set by an explicit manual removal.
REMOVED_ARCHIVED, REMOVED_OUT_OF_SCOPE, REMOVED_UNKNOWN = "archived", "out_of_scope", "unknown"
RECONCILE_REPORTED, RECONCILE_APPLIED, RECONCILE_BLOCKED = "reported", "applied", "blocked"

class SyncRun(Base):
    __tablename__ = "sync_runs"
    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    source_environment: Mapped[str] = mapped_column(String(16), nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    started_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    pages_fetched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    records_seen: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reconcile_status: Mapped[str | None] = mapped_column(String(16))
    reconcile_report: Mapped[dict | None] = mapped_column(JsonDocument)
    records_inserted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    records_updated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        CheckConstraint("source_environment IN ('TEST')", name="source_is_test"),
        CheckConstraint("mode IN ('full','incremental')", name="mode_valid"),
        CheckConstraint("status IN ('running','success','partial','failed')", name="status_valid"),
        # At most one running sync per source and model: blocks concurrent runs.
        Index("uq_sync_runs_one_running", "source_environment", "model", unique=True,
              postgresql_where=text("status = 'running'"), sqlite_where=text("status = 'running'")),
        Index("ix_sync_runs_model_started", "source_environment", "model", "started_at"),
    )

class SyncState(Base):
    __tablename__ = "sync_state"
    source_environment: Mapped[str] = mapped_column(String(16), primary_key=True)
    model: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_success_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    last_attempt_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    # Incremental watermark: records with (write_date, id) greater than this have not been synced yet.
    watermark_write_date: Mapped[str | None] = mapped_column(String(32))
    watermark_id: Mapped[int | None] = mapped_column(BigIntPK)
    __table_args__ = (CheckConstraint("source_environment IN ('TEST')", name="source_is_test"),)

class OdooFieldCatalog(Base):
    __tablename__ = "odoo_field_catalog"
    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    source_environment: Mapped[str] = mapped_column(String(16), nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    field_name: Mapped[str] = mapped_column(String(128), nullable=False)
    field_type: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str | None] = mapped_column(String(256))
    relation: Mapped[str | None] = mapped_column(String(64))
    stored: Mapped[bool | None] = mapped_column()
    discovered_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    __table_args__ = (
        UniqueConstraint("source_environment", "model", "field_name", name="uq_odoo_field_catalog_field"),
        CheckConstraint("source_environment IN ('TEST')", name="source_is_test"),
    )

class OdooRecord(Base):
    __tablename__ = "odoo_records"
    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    source_environment: Mapped[str] = mapped_column(String(16), nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    odoo_id: Mapped[int] = mapped_column(BigIntPK, nullable=False)
    data: Mapped[dict] = mapped_column(JsonDocument, nullable=False)
    odoo_write_date: Mapped[str | None] = mapped_column(String(32))
    first_seen_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    last_synced_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    last_run_id: Mapped[int | None] = mapped_column(BigIntPK, ForeignKey("sync_runs.id"))
    removed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    removal_reason: Mapped[str | None] = mapped_column(String(16))
    __table_args__ = (
        UniqueConstraint("source_environment", "model", "odoo_id", name="uq_odoo_records_external_id"),
        CheckConstraint("removal_reason IS NULL OR removal_reason IN ('archived','out_of_scope','unknown')",
                        name="removal_reason_valid"),
        CheckConstraint("(removed_at IS NULL) = (removal_reason IS NULL)", name="removal_fields_together"),
        CheckConstraint("source_environment IN ('TEST')", name="source_is_test"),
        Index("ix_odoo_records_model_write", "source_environment", "model", "odoo_write_date"),
    )


class SyncLease(Base):
    __tablename__ = "sync_leases"
    source_environment: Mapped[str] = mapped_column(String(16), primary_key=True)
    model: Mapped[str] = mapped_column(String(64), primary_key=True)
    token: Mapped[int] = mapped_column(BigIntPK, nullable=False)
    run_id: Mapped[int | None] = mapped_column(BigIntPK)
    expires_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    __table_args__ = (CheckConstraint("source_environment IN ('TEST')", name="source_is_test"),)
