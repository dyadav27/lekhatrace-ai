"""Vendor master model."""

from enum import StrEnum

from sqlalchemy import CheckConstraint, ForeignKey, ForeignKeyConstraint, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TenantMixin, TimestampMixin, new_uuid


class VendorStatus(StrEnum):
    """Lifecycle status of a vendor master record."""

    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"


class Vendor(TenantMixin, TimestampMixin, Base):
    """Tenant-scoped supplier master record."""

    __tablename__ = "vendors"
    __table_args__ = TenantMixin.tenant_table_args(
        "vendors",
        UniqueConstraint("company_id", "gstin", name="uq_vendor_company_gstin"),
        ForeignKeyConstraint(
            ["company_id", "default_expense_account_id"],
            ["accounts.company_id", "accounts.id"],
            name="fk_vendors_default_account_same_company",
            ondelete="NO ACTION",
        ),
        CheckConstraint("status IN ('ACTIVE','INACTIVE')", name="ck_vendors_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    legal_name: Mapped[str] = mapped_column(String(255), nullable=False)
    trade_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    gstin: Mapped[str | None] = mapped_column(String(15), nullable=True, index=True)
    pan: Mapped[str | None] = mapped_column(String(10), nullable=True)
    state_code: Mapped[str | None] = mapped_column(String(2), nullable=True)
    default_expense_account_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("accounts.id", ondelete="SET NULL"),
        nullable=True,
    )
    msme_udyam_no: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=VendorStatus.ACTIVE.value)
