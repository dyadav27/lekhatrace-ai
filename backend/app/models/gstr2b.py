"""GSTR-2B register record model."""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, MoneyType
from app.models.base import TenantMixin, new_uuid, utcnow


class Gstr2bRecord(TenantMixin, Base):
    """Imported GSTR-2B B2B invoice entry filed by a supplier."""

    __tablename__ = "gstr2b_records"
    __table_args__ = TenantMixin.tenant_table_args(
        "gstr2b_records",
        UniqueConstraint(
            "company_id", "supplier_gstin", "invoice_number", "invoice_date", "return_period",
            name="uq_gstr2b_company_supplier_invoice_period",
        ),
        CheckConstraint(
            "taxable_value >= 0 AND cgst_amount >= 0 AND sgst_amount >= 0 "
            "AND igst_amount >= 0 AND total_tax >= 0",
            name="ck_gstr2b_nonnegative_amounts",
        ),
        CheckConstraint(
            "total_tax = cgst_amount + sgst_amount + igst_amount",
            name="ck_gstr2b_tax_total",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    return_period: Mapped[str] = mapped_column(String(6), nullable=False)
    source_batch: Mapped[str | None] = mapped_column(String(100), nullable=True)
    supplier_gstin: Mapped[str] = mapped_column(String(15), nullable=False, index=True)
    supplier_name: Mapped[str] = mapped_column(String(255), nullable=False)
    invoice_number: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    invoice_date: Mapped[date] = mapped_column(Date, nullable=False)
    taxable_value: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    cgst_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    sgst_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    igst_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    total_tax: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    itc_availability: Mapped[str] = mapped_column(String(32), nullable=False, default="AVAILABLE")
    filing_status: Mapped[str] = mapped_column(String(32), nullable=False, default="FILED")
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )
