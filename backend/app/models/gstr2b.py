"""GSTR-2B register record model."""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, ForeignKeyConstraint, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, JSONType, MoneyType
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
            "AND igst_amount >= 0 AND cess_amount >= 0 AND total_tax >= 0",
            name="ck_gstr2b_nonnegative_amounts",
        ),
        CheckConstraint(
            "total_tax = cgst_amount + sgst_amount + igst_amount + cess_amount",
            name="ck_gstr2b_tax_total",
        ),
        ForeignKeyConstraint(["company_id", "import_batch_id"],
            ["gstr2b_import_batches.company_id", "gstr2b_import_batches.id"],
            name="fk_gstr2b_record_import_batch_company", ondelete="NO ACTION"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    import_batch_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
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
    cess_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    total_tax: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    source_values: Mapped[dict] = mapped_column(JSONType, nullable=False, default=dict)
    itc_availability: Mapped[str] = mapped_column(String(32), nullable=False, default="AVAILABLE")
    filing_status: Mapped[str] = mapped_column(String(32), nullable=False, default="FILED")
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )


class Gstr2bImportBatch(TenantMixin, Base):
    """Private company-scoped CSV preview and confirmation record."""

    __tablename__ = "gstr2b_import_batches"
    __table_args__ = TenantMixin.tenant_table_args(
        "gstr2b_import_batches",
        ForeignKeyConstraint(["company_id", "imported_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_gstr2b_import_actor_company", ondelete="NO ACTION"),
        UniqueConstraint("company_id", "content_sha256", name="uq_gstr2b_import_company_hash"),
        CheckConstraint("status IN ('PREVIEW','CONFIRMED','FAILED')", name="ck_gstr2b_import_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    return_period: Mapped[str] = mapped_column(String(6), nullable=False, index=True)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    imported_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PREVIEW")
    rows_json: Mapped[list] = mapped_column(JSONType, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
