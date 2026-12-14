"""GST reconciliation model linking invoices to GSTR-2B records."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, JSONType, MoneyType
from app.models.base import TenantMixin, new_uuid, utcnow


class GstMatchStatus(StrEnum):
    """Outcome of reconciling a purchase invoice against GSTR-2B."""

    MATCHED = "MATCHED"
    TAX_MISMATCH = "TAX_MISMATCH"
    AMOUNT_MISMATCH = "AMOUNT_MISMATCH"
    MISSING_IN_2B = "MISSING_IN_2B"
    MISSING_IN_BOOKS = "MISSING_IN_BOOKS"
    GSTIN_INVALID = "GSTIN_INVALID"


class GstReconciliation(TenantMixin, Base):
    """Reconciliation result linking an Invoice to a Gstr2bRecord."""

    __tablename__ = "gst_reconciliations"
    __table_args__ = TenantMixin.tenant_table_args(
        "gst_reconciliations",
        TenantMixin.tenant_fk("invoice_id", "invoices", ondelete="CASCADE", name="fk_gst_recon_invoice_company"),
        ForeignKeyConstraint(["company_id", "gstr2b_record_id"], ["gstr2b_records.company_id", "gstr2b_records.id"], name="fk_gst_recon_gstr2b_company", ondelete="NO ACTION"),
        UniqueConstraint("company_id", "reconciliation_key", name="uq_gst_recon_company_key"),
        CheckConstraint("eligible_itc_amount IS NULL OR eligible_itc_amount >= 0", name="ck_gst_recon_itc_nonnegative"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    invoice_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("invoices.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    gstr2b_record_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("gstr2b_records.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    match_status: Mapped[str] = mapped_column(String(32), nullable=False)
    tax_variance: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    taxable_variance: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    mismatch_reasons: Mapped[list[Any]] = mapped_column(JSONType, nullable=False, default=list)
    return_period: Mapped[str] = mapped_column(String(6), nullable=False, default="000000", index=True)
    reconciliation_key: Mapped[str] = mapped_column(String(80), nullable=False)
    match_method: Mapped[str] = mapped_column(String(32), nullable=False, default="DETERMINISTIC")
    comparison_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    decision_status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    decision_reason: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    itc_eligibility: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING_REVIEW")
    itc_decision_source: Mapped[str] = mapped_column(String(24), nullable=False, default="HUMAN_REQUIRED")
    eligible_itc_amount: Mapped[Decimal | None] = mapped_column(MoneyType, nullable=True)
    itc_decision_reason: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    reconciled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
    )
