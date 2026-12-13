"""Persisted evidence-grounded invoice line account recommendations and decisions."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, JSON, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TenantMixin, new_uuid, utcnow


class InvoiceLineClassification(TenantMixin, Base):
    __tablename__ = "invoice_line_classifications"
    __table_args__ = TenantMixin.tenant_table_args(
        "invoice_line_classifications",
        UniqueConstraint("company_id", "invoice_line_id", name="uq_line_classification_company_line"),
        TenantMixin.tenant_fk("invoice_line_id", "invoice_line_items", ondelete="CASCADE", name="fk_line_classification_line_company"),
        ForeignKeyConstraint(["company_id", "recommended_account_id"], ["accounts.company_id", "accounts.id"], name="fk_line_classification_recommended_account_company", ondelete="NO ACTION"),
        ForeignKeyConstraint(["company_id", "decision_account_id"], ["accounts.company_id", "accounts.id"], name="fk_line_classification_decision_account_company", ondelete="NO ACTION"),
        ForeignKeyConstraint(["company_id", "decided_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_line_classification_decider_membership", ondelete="NO ACTION"),
        CheckConstraint("confidence IS NULL OR (confidence >= 0 AND confidence <= 1)", name="ck_line_classification_confidence"),
        CheckConstraint("recommendation_source IN ('AI','DETERMINISTIC','INSUFFICIENT_EVIDENCE')", name="ck_line_classification_source"),
        CheckConstraint("decision IS NULL OR decision IN ('ACCEPTED','REJECTED','MANUAL_OVERRIDE')", name="ck_line_classification_decision"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    invoice_line_id: Mapped[str] = mapped_column(String(36), nullable=False)
    recommended_account_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)
    recommendation_source: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    decision: Mapped[str | None] = mapped_column(String(32), nullable=True)
    decision_account_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    decided_by_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
