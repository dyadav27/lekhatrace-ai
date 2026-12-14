"""Persistent, tenant-scoped orchestration records for invoice accounting workflows."""

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, JSONType
from app.models.base import TenantMixin, new_uuid, utcnow


class AccountingWorkflow(TenantMixin, Base):
    __tablename__ = "accounting_workflows"
    __table_args__ = TenantMixin.tenant_table_args(
        "accounting_workflows",
        TenantMixin.tenant_fk("document_id", "documents", name="fk_accounting_workflows_document_company"),
        TenantMixin.tenant_fk("invoice_id", "invoices", name="fk_accounting_workflows_invoice_company"),
        ForeignKeyConstraint(["company_id", "initiated_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_accounting_workflows_actor_company"),
        UniqueConstraint("company_id", "document_id", name="uq_accounting_workflow_document"),
        CheckConstraint("status IN ('QUEUED','PROCESSING','NEEDS_REVIEW','READY_FOR_VOUCHER','VOUCHER_DRAFTED','APPROVED','COMPLETED','FAILED','CANCELLED')", name="ck_accounting_workflow_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    document_id: Mapped[str] = mapped_column(String(36), ForeignKey("documents.id"), nullable=False, index=True)
    invoice_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("invoices.id"), nullable=True, index=True)
    initiated_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="QUEUED", index=True)
    current_step: Mapped[str] = mapped_column(String(64), nullable=False, default="DOCUMENT_READINESS")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    workflow_version: Mapped[str] = mapped_column(String(24), nullable=False, default="1")
    correlation_id: Mapped[str] = mapped_column(String(36), nullable=False, default=new_uuid, unique=True)
    error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    safe_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    steps: Mapped[list["AccountingWorkflowStep"]] = relationship(back_populates="workflow", cascade="all, delete-orphan", order_by="AccountingWorkflowStep.created_at", foreign_keys="AccountingWorkflowStep.workflow_id")


class AccountingWorkflowStep(TenantMixin, Base):
    __tablename__ = "accounting_workflow_steps"
    __table_args__ = TenantMixin.tenant_table_args(
        "accounting_workflow_steps",
        TenantMixin.tenant_fk("workflow_id", "accounting_workflows", ondelete="CASCADE", name="fk_accounting_workflow_steps_workflow_company"),
        UniqueConstraint("company_id", "workflow_id", "step_key", "attempt_number", name="uq_accounting_workflow_step_attempt"),
        CheckConstraint("status IN ('STARTED','COMPLETED','FAILED','NEEDS_REVIEW','SKIPPED')", name="ck_accounting_workflow_step_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    workflow_id: Mapped[str] = mapped_column(String(36), ForeignKey("accounting_workflows.id", ondelete="CASCADE"), nullable=False, index=True)
    step_key: Mapped[str] = mapped_column(String(64), nullable=False)
    step_name: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    input_references: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    output_references: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    safe_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    requires_human: Mapped[bool] = mapped_column(nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    workflow: Mapped[AccountingWorkflow] = relationship(back_populates="steps", foreign_keys=[workflow_id])
