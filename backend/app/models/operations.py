"""Persistent company-scoped financial operations events, work items, and notices."""
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TenantMixin, new_uuid, utcnow


class OperationalEvent(TenantMixin, Base):
    __tablename__ = "operational_events"
    __table_args__ = TenantMixin.tenant_table_args(
        __tablename__,
        UniqueConstraint("company_id", "idempotency_key", name="uq_ops_event_idempotency"),
        CheckConstraint("status IN ('PENDING','PROCESSING','RETRY_PENDING','COMPLETED','DEAD')", name="ck_ops_event_status"),
        CheckConstraint("attempt_count >= 0 AND max_attempts > 0", name="ck_ops_event_attempts"),
        Index("ix_ops_event_claim", "status", "available_at", "lease_expires_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    source_module: Mapped[str] = mapped_column(String(64), nullable=False)
    source_record_id: Mapped[str] = mapped_column(String(36), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(180), nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    safe_metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING", index=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    lease_owner: Mapped[str | None] = mapped_column(String(100))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_category: Mapped[str | None] = mapped_column(String(64))
    safe_last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OperationalWorkItem(TenantMixin, Base):
    __tablename__ = "operational_work_items"
    __table_args__ = TenantMixin.tenant_table_args(
        __tablename__,
        TenantMixin.tenant_fk("workflow_id", "accounting_workflows", name="fk_ops_workflow_company"),
        ForeignKeyConstraint(["company_id", "assigned_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_ops_work_assignee_company"),
        UniqueConstraint("company_id", "idempotency_key", name="uq_ops_work_idempotency"),
        CheckConstraint("status IN ('OPEN','IN_PROGRESS','WAITING_FOR_REVIEW','BLOCKED','RESOLVED','DISMISSED')", name="ck_ops_work_status"),
        CheckConstraint("priority IN ('CRITICAL','HIGH','MEDIUM','LOW')", name="ck_ops_work_priority"),
        Index("ix_ops_work_queue", "company_id", "status", "priority", "updated_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    work_type: Mapped[str] = mapped_column(String(48), nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    explanation: Mapped[str] = mapped_column(String(1000), nullable=False)
    source_references_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    workflow_id: Mapped[str | None] = mapped_column(String(36))
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(180), nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default="MEDIUM")
    priority_is_manual: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    priority_reason: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="OPEN", index=True)
    assigned_user_id: Mapped[str | None] = mapped_column(String(36))
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution_details: Mapped[str | None] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class OperationalWorkItemHistory(TenantMixin, Base):
    __tablename__ = "operational_work_item_history"
    __table_args__ = TenantMixin.tenant_table_args(
        __tablename__,
        TenantMixin.tenant_fk("work_item_id", "operational_work_items", ondelete="CASCADE", name="fk_ops_work_history_item_company"),
        ForeignKeyConstraint(["company_id", "actor_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_ops_work_history_actor_company"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    work_item_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    actor_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class OperationalNotification(TenantMixin, Base):
    __tablename__ = "operational_notifications"
    __table_args__ = TenantMixin.tenant_table_args(
        __tablename__,
        ForeignKeyConstraint(["company_id", "user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_ops_notification_user_company"),
        ForeignKeyConstraint(["company_id", "work_item_id"], ["operational_work_items.company_id", "operational_work_items.id"], name="fk_ops_notification_item_company"),
        UniqueConstraint("company_id", "idempotency_key", name="uq_ops_notification_idempotency"),
        Index("ix_ops_notification_user_unread", "company_id", "user_id", "read_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str | None] = mapped_column(String(36))
    work_item_id: Mapped[str | None] = mapped_column(String(36))
    notification_type: Mapped[str] = mapped_column(String(48), nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(180), nullable=False)
    navigation_path: Mapped[str] = mapped_column(String(240), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OperationalWorkerRun(TenantMixin, Base):
    __tablename__ = "operational_worker_runs"
    __table_args__ = TenantMixin.tenant_table_args(
        __tablename__,
        CheckConstraint("status IN ('RUNNING','COMPLETED','PARTIAL','FAILED')", name="ck_ops_worker_status"),
        Index("ix_ops_worker_company_started", "company_id", "started_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    worker_id: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    events_claimed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    work_items_refreshed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    safe_error: Mapped[str | None] = mapped_column(String(500))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
