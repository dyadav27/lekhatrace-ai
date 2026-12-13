"""VendorAccountingRule model for tenant-scoped expense classification memory."""

from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, ForeignKey, ForeignKeyConstraint, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, ConfidenceType, JSONType
from app.models.base import TenantMixin, TimestampMixin, new_uuid


class VendorAccountingRule(TenantMixin, TimestampMixin, Base):
    """Human-approved or learned accounting rule mapping a vendor to an expense account."""

    __tablename__ = "vendor_accounting_rules"
    __table_args__ = TenantMixin.tenant_table_args(
        "vendor_accounting_rules",
        TenantMixin.tenant_fk("vendor_id", "vendors", ondelete="CASCADE", name="fk_vendor_rules_vendor_company"),
        ForeignKeyConstraint(["company_id", "account_id"], ["accounts.company_id", "accounts.id"], name="fk_vendor_rules_account_company", ondelete="RESTRICT"),
        ForeignKeyConstraint(["company_id", "approved_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_vendor_rules_approver_membership", ondelete="NO ACTION"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    vendor_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("vendors.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    account_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("accounts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    rule_type: Mapped[str] = mapped_column(String(50), nullable=False, default="DEFAULT_EXPENSE")
    conditions: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    confidence: Mapped[Decimal] = mapped_column(
        ConfidenceType,
        nullable=False,
        default=Decimal("1.0000"),
    )
    approved_by_user_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
