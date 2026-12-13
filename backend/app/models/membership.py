"""CompanyMembership RBAC tenant mapping model."""

from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import TenantMixin, new_uuid, utcnow

if TYPE_CHECKING:
    from app.models.company import Company
    from app.models.user import User


class UserRole(StrEnum):
    """Supported per-company RBAC roles."""

    OWNER = "OWNER"
    CA_REVIEWER = "CA_REVIEWER"
    ACCOUNTANT = "ACCOUNTANT"
    VIEWER = "VIEWER"


class CompanyMembership(TenantMixin, Base):
    """Tenant membership mapping a user to a company with an explicit RBAC role."""

    __tablename__ = "company_memberships"
    __table_args__ = TenantMixin.tenant_table_args(
        "company_memberships",
        UniqueConstraint("company_id", "user_id", name="uq_company_user"),
        CheckConstraint(
            "role IN ('OWNER','CA_REVIEWER','ACCOUNTANT','VIEWER')",
            name="ck_company_memberships_role",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False, default=UserRole.VIEWER.value)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )

    company: Mapped["Company"] = relationship(back_populates="memberships")
    user: Mapped["User"] = relationship(back_populates="memberships")
