"""Durable invoice processing state and append-only human review history."""

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, JSONType
from app.models.base import TenantMixin, new_uuid, utcnow


class ProcessingStatus(StrEnum):
    QUEUED = "QUEUED"
    PROCESSING = "PROCESSING"
    EXTRACTED = "EXTRACTED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    REVIEWED = "REVIEWED"
    FAILED = "FAILED"


class InvoiceProcessingJob(TenantMixin, Base):
    __tablename__ = "invoice_processing_jobs"
    __table_args__ = TenantMixin.tenant_table_args(
        "invoice_processing_jobs",
        TenantMixin.tenant_fk("document_id", "documents", ondelete="CASCADE", name="fk_processing_jobs_document_company"),
        CheckConstraint("status IN ('QUEUED','PROCESSING','EXTRACTED','NEEDS_REVIEW','REVIEWED','FAILED')", name="ck_processing_jobs_status"),
        Index("uq_invoice_processing_active_document", "company_id", "document_id", unique=True,
              sqlite_where=text("status IN ('QUEUED','PROCESSING','EXTRACTED','NEEDS_REVIEW','REVIEWED')"),
              postgresql_where=text("status IN ('QUEUED','PROCESSING','EXTRACTED','NEEDS_REVIEW','REVIEWED')")),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    document_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default=ProcessingStatus.QUEUED.value)
    engine_name: Mapped[str | None] = mapped_column(String(80))
    pages_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, nullable=False, default=list)
    extraction_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    validation_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, nullable=False, default=list)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    requested_by_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class InvoiceReviewHistory(TenantMixin, Base):
    __tablename__ = "invoice_review_history"
    __table_args__ = TenantMixin.tenant_table_args(
        "invoice_review_history",
        TenantMixin.tenant_fk("processing_job_id", "invoice_processing_jobs", ondelete="CASCADE", name="fk_review_history_job_company"),
        ForeignKeyConstraint(["company_id", "reviewed_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_review_history_reviewer_membership", ondelete="NO ACTION"),
        Index("ix_invoice_review_history_job_created", "company_id", "processing_job_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    processing_job_id: Mapped[str] = mapped_column(String(36), nullable=False)
    reviewed_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    changes_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
