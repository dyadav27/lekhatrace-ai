"""Durable specialist-agent tasks, attempts, and evidence-linked artifacts."""

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TenantMixin, new_uuid, utcnow


class AgentTask(TenantMixin, Base):
    __tablename__ = "agent_tasks"
    __table_args__ = TenantMixin.tenant_table_args(
        "agent_tasks",
        TenantMixin.tenant_fk("workflow_id", "accounting_workflows", name="fk_agent_tasks_workflow_company"),
        ForeignKeyConstraint(["company_id", "requested_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_agent_task_requester_company", ondelete="NO ACTION"),
        UniqueConstraint("company_id", "workflow_id", "task_key", name="uq_agent_task_workflow_key"),
        UniqueConstraint("company_id", "idempotency_key", name="uq_agent_task_idempotency"),
        UniqueConstraint("company_id", "workflow_id", "id", name="uq_agent_task_workflow_id"),
        CheckConstraint("status IN ('PENDING','RUNNING','COMPLETED','FAILED','RETRY_PENDING','BLOCKED','CANCELLED','REVIEW_REQUIRED')", name="ck_agent_task_status"),
        CheckConstraint("retry_count >= 0 AND max_retries >= 0 AND timeout_seconds > 0", name="ck_agent_task_retry_timeout"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    workflow_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    task_key: Mapped[str] = mapped_column(String(80), nullable=False)
    task_type: Mapped[str] = mapped_column(String(64), nullable=False)
    agent_name: Mapped[str] = mapped_column(String(80), nullable=False)
    agent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING", index=True)
    dependencies_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    input_reference_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    idempotency_key: Mapped[str] = mapped_column(String(180), nullable=False)
    requested_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    provider_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    safe_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class AgentTaskAttempt(TenantMixin, Base):
    __tablename__ = "agent_task_attempts"
    __table_args__ = TenantMixin.tenant_table_args(
        "agent_task_attempts",
        ForeignKeyConstraint(["company_id", "workflow_id", "task_id"],
            ["agent_tasks.company_id", "agent_tasks.workflow_id", "agent_tasks.id"],
            name="fk_agent_attempt_task_company", ondelete="CASCADE"),
        UniqueConstraint("company_id", "task_id", "attempt_number", name="uq_agent_attempt_number"),
        CheckConstraint("status IN ('RUNNING','COMPLETED','FAILED','RETRY_PENDING','BLOCKED','CANCELLED','REVIEW_REQUIRED')", name="ck_agent_attempt_status"),
        CheckConstraint("attempt_number > 0 AND (duration_ms IS NULL OR duration_ms >= 0)", name="ck_agent_attempt_duration"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    workflow_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    task_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    agent_name: Mapped[str] = mapped_column(String(80), nullable=False)
    agent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="RUNNING")
    provider_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    input_reference_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    artifact_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    safe_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WorkflowArtifact(TenantMixin, Base):
    __tablename__ = "workflow_artifacts"
    __table_args__ = TenantMixin.tenant_table_args(
        "workflow_artifacts",
        ForeignKeyConstraint(["company_id", "workflow_id", "task_id"],
            ["agent_tasks.company_id", "agent_tasks.workflow_id", "agent_tasks.id"],
            name="fk_workflow_artifact_task_company", ondelete="CASCADE"),
        ForeignKeyConstraint(["company_id", "created_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_workflow_artifact_creator_company", ondelete="NO ACTION"),
        CheckConstraint("validation_status IN ('VALIDATED','REVIEW_REQUIRED','REJECTED')", name="ck_workflow_artifact_validation"),
        CheckConstraint("human_review_status IN ('NOT_REQUIRED','PENDING','ACKNOWLEDGED','REJECTED')", name="ck_workflow_artifact_human_review"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    workflow_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    task_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    artifact_type: Mapped[str] = mapped_column(String(64), nullable=False)
    source_agent: Mapped[str] = mapped_column(String(80), nullable=False)
    agent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    source_references_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    evidence_references_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    confidence_dimensions_json: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False, default=dict)
    validation_status: Mapped[str] = mapped_column(String(24), nullable=False, default="VALIDATED")
    human_review_status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    created_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    artifact_hash: Mapped[str] = mapped_column(String(64), nullable=False)
