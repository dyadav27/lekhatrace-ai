"""ApprovalDecision model gating voucher posting."""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, ForeignKeyConstraint, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TenantMixin, new_uuid, utcnow


class ApprovalAction(StrEnum):
    """Decision types recorded by a CA Reviewer or Owner."""

    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    CHANGES_REQUESTED = "CHANGES_REQUESTED"


class ApprovalDecision(TenantMixin, Base):
    """Human-in-the-loop review decision gating voucher posting."""

    __tablename__ = "approval_decisions"
    __table_args__ = TenantMixin.tenant_table_args(
        "approval_decisions",
        ForeignKeyConstraint(["company_id", "invoice_id"], ["invoices.company_id", "invoices.id"], name="fk_approval_invoice_company", ondelete="NO ACTION"),
        TenantMixin.tenant_fk("voucher_id", "vouchers", ondelete="CASCADE", name="fk_approval_voucher_company"),
        ForeignKeyConstraint(["company_id", "decided_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_approval_decider_membership"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    invoice_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("invoices.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    voucher_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("vouchers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    decided_by_user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    comments: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
    )
