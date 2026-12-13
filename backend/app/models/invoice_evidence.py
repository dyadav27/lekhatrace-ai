"""InvoiceFieldEvidence model for field-level extraction provenance and verification."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import DateTime, ForeignKey, ForeignKeyConstraint, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, ConfidenceType, JSONType
from app.models.base import TenantMixin, new_uuid, utcnow


class VerificationStatus(StrEnum):
    """Verification state of an extracted invoice field."""

    UNVERIFIED = "UNVERIFIED"
    VERIFIED = "VERIFIED"
    CORRECTED = "CORRECTED"
    FLAGGED = "FLAGGED"


class InvoiceFieldEvidence(TenantMixin, Base):
    """Field-level extraction evidence linking an invoice attribute back to document source."""

    __tablename__ = "invoice_field_evidences"
    __table_args__ = TenantMixin.tenant_table_args(
        "invoice_field_evidences",
        TenantMixin.tenant_fk("invoice_id", "invoices", ondelete="CASCADE", name="fk_evidence_invoice_company"),
        TenantMixin.tenant_fk("document_id", "documents", ondelete="CASCADE", name="fk_evidence_document_company"),
        ForeignKeyConstraint(["company_id", "verified_by"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_evidence_verifier_membership", ondelete="NO ACTION"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    invoice_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("invoices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    document_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    field_name: Mapped[str] = mapped_column(String(100), nullable=False)
    extracted_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bounding_box: Mapped[dict[str, Any] | list[Any] | None] = mapped_column(JSONType, nullable=True)
    extraction_confidence: Mapped[Decimal] = mapped_column(
        ConfidenceType,
        nullable=False,
        default=Decimal("0.0000"),
    )
    verification_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=VerificationStatus.UNVERIFIED.value,
    )
    verified_by: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )
