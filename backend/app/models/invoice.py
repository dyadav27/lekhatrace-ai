"""InvoiceExtraction, Invoice, and InvoiceLineItem models."""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, ConfidenceType, JSONType, MoneyType, QtyType, RateType
from app.models.base import TenantMixin, TimestampMixin, new_uuid, utcnow


class InvoiceStatus(StrEnum):
    """Workflow status of a structured purchase invoice."""

    EXTRACTED = "EXTRACTED"
    RECONCILED = "RECONCILED"
    READY_FOR_APPROVAL = "READY_FOR_APPROVAL"
    APPROVED_POSTED = "APPROVED_POSTED"
    REJECTED = "REJECTED"


class InvoiceExtraction(TenantMixin, Base):
    """Raw AI or deterministic extraction payload linked to a Document."""

    __tablename__ = "invoice_extractions"
    __table_args__ = TenantMixin.tenant_table_args(
        "invoice_extractions",
        TenantMixin.tenant_fk(
            "document_id", "documents", ondelete="CASCADE", name="fk_invoice_extractions_document_company"
        ),
        CheckConstraint(
            "confidence_score >= 0 AND confidence_score <= 1",
            name="ck_invoice_extractions_confidence_range",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    document_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider_name: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    raw_structured_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    confidence_score: Mapped[Decimal] = mapped_column(
        ConfidenceType,
        nullable=False,
        default=Decimal("0.0000"),
    )
    validation_passed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    validation_errors: Mapped[list[Any]] = mapped_column(JSONType, nullable=False, default=list)
    workflow_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )


class Invoice(TenantMixin, TimestampMixin, Base):
    """Structured purchase invoice header derived from an extraction."""

    __tablename__ = "invoices"
    __table_args__ = TenantMixin.tenant_table_args(
        "invoices",
        Index("ix_invoices_company_number", "company_id", "invoice_number"),
        Index(
            "uq_invoices_company_identity_key",
            "company_id",
            "invoice_identity_key",
            unique=True,
            sqlite_where=text("invoice_identity_key IS NOT NULL"),
            postgresql_where=text("invoice_identity_key IS NOT NULL"),
        ),
        ForeignKeyConstraint(
            ["company_id", "document_id"],
            ["documents.company_id", "documents.id"],
            name="fk_invoices_document_company",
            ondelete="NO ACTION",
        ),
        ForeignKeyConstraint(
            ["company_id", "latest_extraction_id"],
            ["invoice_extractions.company_id", "invoice_extractions.id"],
            name="fk_invoices_extraction_company",
            ondelete="NO ACTION",
        ),
        ForeignKeyConstraint(
            ["company_id", "vendor_id"],
            ["vendors.company_id", "vendors.id"],
            name="fk_invoices_vendor_company",
            ondelete="NO ACTION",
        ),
        CheckConstraint(
            "taxable_amount >= 0 AND cgst_amount >= 0 AND sgst_amount >= 0 "
            "AND igst_amount >= 0 AND cess_amount >= 0 AND total_amount >= 0 "
            "AND other_charges >= 0 AND discount_amount >= 0",
            name="ck_invoices_nonnegative_amounts",
        ),
        CheckConstraint(
            "workflow_status IN ('EXTRACTED','RECONCILED','READY_FOR_APPROVAL','APPROVED_POSTED','REJECTED')",
            name="ck_invoices_workflow_status",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    document_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("documents.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    latest_extraction_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("invoice_extractions.id", ondelete="SET NULL"),
        nullable=True,
    )
    vendor_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("vendors.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    invoice_number: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    invoice_identity_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    invoice_date: Mapped[date] = mapped_column(Date, nullable=False)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    place_of_supply_state_code: Mapped[str | None] = mapped_column(String(2), nullable=True)
    place_of_supply_extracted: Mapped[str | None] = mapped_column(String(100), nullable=True)
    vendor_gstin_extracted: Mapped[str | None] = mapped_column(String(15), nullable=True)
    vendor_name_extracted: Mapped[str] = mapped_column(String(255), nullable=False)
    buyer_gstin_extracted: Mapped[str | None] = mapped_column(String(15), nullable=True)
    buyer_name_extracted: Mapped[str | None] = mapped_column(String(255), nullable=True)
    supplier_address_extracted: Mapped[str | None] = mapped_column(String(500), nullable=True)
    supplier_state_extracted: Mapped[str | None] = mapped_column(String(100), nullable=True)
    supplier_contact_extracted: Mapped[str | None] = mapped_column(String(255), nullable=True)
    buyer_address_extracted: Mapped[str | None] = mapped_column(String(500), nullable=True)
    buyer_state_extracted: Mapped[str | None] = mapped_column(String(100), nullable=True)
    document_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    purchase_order_number: Mapped[str | None] = mapped_column(String(100), nullable=True)
    reverse_charge: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    payment_terms: Mapped[str | None] = mapped_column(String(255), nullable=True)

    taxable_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    cgst_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    sgst_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    igst_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    cess_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    other_charges: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    discount_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    amount_payable: Mapped[Decimal | None] = mapped_column(MoneyType, nullable=True)
    round_off: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    total_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))

    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    workflow_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=InvoiceStatus.EXTRACTED.value,
    )

    line_items: Mapped[list["InvoiceLineItem"]] = relationship(
        back_populates="invoice",
        cascade="all, delete-orphan",
        order_by="InvoiceLineItem.line_number",
        foreign_keys="InvoiceLineItem.invoice_id",
    )


class InvoiceLineItem(TenantMixin, Base):
    """Line item belonging to a structured Invoice."""

    __tablename__ = "invoice_line_items"
    __table_args__ = TenantMixin.tenant_table_args(
        "invoice_line_items",
        UniqueConstraint("company_id", "invoice_id", "line_number", name="uq_invoice_line_number"),
        TenantMixin.tenant_fk(
            "invoice_id", "invoices", ondelete="CASCADE", name="fk_invoice_lines_invoice_company"
        ),
        ForeignKeyConstraint(
            ["company_id", "suggested_account_id"],
            ["accounts.company_id", "accounts.id"],
            name="fk_invoice_lines_account_company",
            ondelete="NO ACTION",
        ),
        CheckConstraint(
            "unit_price >= 0 AND taxable_amount >= 0 AND cgst_amount >= 0 "
            "AND sgst_amount >= 0 AND igst_amount >= 0 AND line_total >= 0",
            name="ck_invoice_lines_nonnegative_amounts",
        ),
        CheckConstraint("gst_rate >= 0 AND gst_rate <= 100", name="ck_invoice_lines_gst_rate_range"),
        CheckConstraint("discount_amount >= 0", name="ck_invoice_lines_discount_nonnegative"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    invoice_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("invoices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    hsn_sac_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    quantity: Mapped[Decimal] = mapped_column(QtyType, nullable=False, default=Decimal("1.0000"))
    unit_price: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    discount_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    taxable_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    gst_rate: Mapped[Decimal] = mapped_column(RateType, nullable=False, default=Decimal("0.0000"))
    cgst_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    sgst_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    igst_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    line_total: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    suggested_account_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("accounts.id", ondelete="SET NULL"),
        nullable=True,
    )

    invoice: Mapped["Invoice"] = relationship(back_populates="line_items", foreign_keys=[invoice_id])
