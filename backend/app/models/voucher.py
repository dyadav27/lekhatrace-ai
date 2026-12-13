"""Proposed Voucher and VoucherLine models."""

from datetime import date
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import CheckConstraint, Date, ForeignKey, ForeignKeyConstraint, Index, Integer, JSON, Numeric, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, MoneyType
from app.models.base import TenantMixin, TimestampMixin, new_uuid


class VoucherStatus(StrEnum):
    """Lifecycle states of a proposed accounting voucher."""

    PROPOSED = "PROPOSED"
    APPROVED = "APPROVED"
    POSTED = "POSTED"
    REJECTED = "REJECTED"
    REVERSED = "REVERSED"


class Voucher(TenantMixin, TimestampMixin, Base):
    """Proposed or approved accounting voucher prior to immutable ledger posting."""

    __tablename__ = "vouchers"
    __table_args__ = TenantMixin.tenant_table_args(
        "vouchers",
        UniqueConstraint("company_id", "voucher_number", name="uq_vouchers_company_number"),
        Index("uq_vouchers_company_invoice", "company_id", "invoice_id", unique=True, sqlite_where=text("invoice_id IS NOT NULL"), postgresql_where=text("invoice_id IS NOT NULL")),
        ForeignKeyConstraint(["company_id", "invoice_id"], ["invoices.company_id", "invoices.id"], name="fk_vouchers_invoice_company", ondelete="NO ACTION"),
        ForeignKeyConstraint(["company_id", "vendor_id"], ["vendors.company_id", "vendors.id"], name="fk_vouchers_vendor_company", ondelete="NO ACTION"),
        CheckConstraint("status IN ('PROPOSED','APPROVED','POSTED','REJECTED','REVERSED')", name="ck_vouchers_status"),
        CheckConstraint("total_debit >= 0 AND total_credit >= 0", name="ck_vouchers_nonnegative_totals"),
        CheckConstraint("gst_treatment IN ('UNASSESSED','ELIGIBLE','INELIGIBLE')", name="ck_vouchers_gst_treatment"),
        CheckConstraint("vendor_match_confidence IS NULL OR (vendor_match_confidence >= 0 AND vendor_match_confidence <= 1)", name="ck_vouchers_vendor_confidence"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    invoice_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("invoices.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    voucher_number: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    voucher_type: Mapped[str] = mapped_column(String(32), nullable=False, default="PURCHASE")
    voucher_date: Mapped[date] = mapped_column(Date, nullable=False)
    narration: Mapped[str] = mapped_column(Text, nullable=False)
    total_debit: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    total_credit: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=VoucherStatus.PROPOSED.value)
    generated_by: Mapped[str] = mapped_column(String(64), nullable=False, default="AI_AGENT")
    vendor_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    vendor_match_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)
    gst_treatment: Mapped[str] = mapped_column(String(24), nullable=False, default="UNASSESSED")

    lines: Mapped[list["VoucherLine"]] = relationship(
        back_populates="voucher",
        cascade="all, delete-orphan",
        order_by="VoucherLine.line_number",
        foreign_keys="VoucherLine.voucher_id",
    )


class VoucherLine(TenantMixin, Base):
    """Individual debit or credit leg of a Voucher."""

    __tablename__ = "voucher_lines"
    __table_args__ = TenantMixin.tenant_table_args(
        "voucher_lines",
        UniqueConstraint("company_id", "voucher_id", "line_number", name="uq_voucher_line_number"),
        TenantMixin.tenant_fk("voucher_id", "vouchers", ondelete="CASCADE", name="fk_voucher_lines_voucher_company"),
        ForeignKeyConstraint(["company_id", "account_id"], ["accounts.company_id", "accounts.id"], name="fk_voucher_lines_account_company", ondelete="RESTRICT"),
        CheckConstraint("debit_amount >= 0 AND credit_amount >= 0", name="ck_voucher_lines_nonnegative"),
        CheckConstraint("NOT (debit_amount > 0 AND credit_amount > 0)", name="ck_voucher_lines_one_sided"),
        ForeignKeyConstraint(["company_id", "source_invoice_line_id"], ["invoice_line_items.company_id", "invoice_line_items.id"], name="fk_voucher_line_source_invoice_company", ondelete="NO ACTION"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    voucher_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("vouchers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    account_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("accounts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    debit_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    credit_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    source_invoice_line_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_evidence_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    classification_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    voucher: Mapped["Voucher"] = relationship(back_populates="lines", foreign_keys=[voucher_id])
