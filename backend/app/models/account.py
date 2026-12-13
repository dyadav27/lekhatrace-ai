"""Chart of Accounts model."""

from enum import StrEnum

from sqlalchemy import Boolean, CheckConstraint, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TenantMixin, TimestampMixin, new_uuid


class AccountType(StrEnum):
    """Standard double-entry accounting categories."""

    ASSET = "ASSET"
    LIABILITY = "LIABILITY"
    EQUITY = "EQUITY"
    INCOME = "INCOME"
    EXPENSE = "EXPENSE"


class NormalBalance(StrEnum):
    """Normal side of an account in double-entry bookkeeping."""

    DEBIT = "DEBIT"
    CREDIT = "CREDIT"


class Account(TenantMixin, TimestampMixin, Base):
    """Tenant-scoped Chart of Accounts entry."""

    __tablename__ = "accounts"
    __table_args__ = TenantMixin.tenant_table_args(
        "accounts",
        UniqueConstraint("company_id", "code", name="uq_account_company_code"),
        CheckConstraint(
            "account_type IN ('ASSET','LIABILITY','EQUITY','INCOME','EXPENSE')",
            name="ck_accounts_account_type",
        ),
        CheckConstraint("normal_balance IN ('DEBIT','CREDIT')", name="ck_accounts_normal_balance"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    code: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    account_type: Mapped[str] = mapped_column(String(32), nullable=False)
    sub_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    normal_balance: Mapped[str] = mapped_column(String(10), nullable=False)
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
