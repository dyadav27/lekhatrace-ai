"""Versioned, evidence-linked GST return preparation records."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKeyConstraint, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, JSONType
from app.models.base import TenantMixin, new_uuid, utcnow


class GstRegistration(TenantMixin, Base):
    """Company GSTIN registration; one company may operate multiple GSTINs."""
    __tablename__ = "gst_registrations"
    __table_args__ = TenantMixin.tenant_table_args(
        "gst_registrations",
        UniqueConstraint("company_id", "gstin", name="uq_gst_registration_company_gstin"),
        CheckConstraint("length(gstin) = 15", name="ck_gst_registration_gstin_length"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    gstin: Mapped[str] = mapped_column(String(15), nullable=False, index=True)
    state_code: Mapped[str] = mapped_column(String(2), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class GstReturnPreparation(TenantMixin, Base):
    """Immutable-by-version preparation snapshot for GSTR-1 or GSTR-3B."""
    __tablename__ = "gst_return_preparations"
    __table_args__ = TenantMixin.tenant_table_args(
        "gst_return_preparations",
        ForeignKeyConstraint(["company_id", "registration_id"],
            ["gst_registrations.company_id", "gst_registrations.id"],
            name="fk_gst_return_registration_company", ondelete="NO ACTION"),
        ForeignKeyConstraint(["company_id", "prepared_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_gst_return_preparer_company", ondelete="NO ACTION"),
        ForeignKeyConstraint(["company_id", "reviewed_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_gst_return_reviewer_company", ondelete="NO ACTION"),
        ForeignKeyConstraint(["company_id", "approved_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_gst_return_approver_company", ondelete="NO ACTION"),
        UniqueConstraint("company_id", "registration_id", "tax_period", "return_type", "version",
                         name="uq_gst_return_preparation_version"),
        CheckConstraint("return_type IN ('GSTR1','GSTR3B')", name="ck_gst_return_type"),
        CheckConstraint("status IN ('DRAFT','VALIDATION_REQUIRED','READY_FOR_REVIEW','REVIEWED','APPROVED','LOCKED','SUPERSEDED')",
                        name="ck_gst_return_status"),
        CheckConstraint("version >= 1", name="ck_gst_return_version_positive"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    registration_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    financial_year: Mapped[str] = mapped_column(String(9), nullable=False)
    tax_period: Mapped[str] = mapped_column(String(6), nullable=False, index=True)
    return_type: Mapped[str] = mapped_column(String(8), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="DRAFT")
    ruleset_version: Mapped[str] = mapped_column(String(32), nullable=False)
    calculation_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    prepared_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    reviewed_by_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    approved_by_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    summary_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    sources_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, nullable=False, default=list)
    issues_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, nullable=False, default=list)
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class GstReturnReviewDecision(TenantMixin, Base):
    """Append-only review, approval, locking, and supersession history."""
    __tablename__ = "gst_return_review_decisions"
    __table_args__ = TenantMixin.tenant_table_args(
        "gst_return_review_decisions",
        ForeignKeyConstraint(["company_id", "preparation_id"],
            ["gst_return_preparations.company_id", "gst_return_preparations.id"],
            name="fk_gst_return_decision_preparation_company", ondelete="NO ACTION"),
        ForeignKeyConstraint(["company_id", "actor_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_gst_return_decision_actor_company", ondelete="NO ACTION"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    preparation_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    actor_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    previous_status: Mapped[str] = mapped_column(String(24), nullable=False)
    new_status: Mapped[str] = mapped_column(String(24), nullable=False)
    comments: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
