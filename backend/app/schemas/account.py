"""Chart of Accounts request and response schemas."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.account import AccountType, NormalBalance

DEFAULT_NORMAL_BALANCE: dict[AccountType, NormalBalance] = {
    AccountType.ASSET: NormalBalance.DEBIT,
    AccountType.EXPENSE: NormalBalance.DEBIT,
    AccountType.LIABILITY: NormalBalance.CREDIT,
    AccountType.EQUITY: NormalBalance.CREDIT,
    AccountType.INCOME: NormalBalance.CREDIT,
}


class AccountCreate(BaseModel):
    """Create a tenant-scoped Chart of Accounts entry."""

    code: str = Field(min_length=1, max_length=20)
    name: str = Field(min_length=1, max_length=255)
    account_type: AccountType
    sub_type: str | None = Field(default=None, max_length=64)
    normal_balance: NormalBalance | None = None
    is_active: bool = True

    @field_validator("code", "name")
    @classmethod
    def strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank.")
        return cleaned

    @field_validator("sub_type")
    @classmethod
    def strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def populate_normal_balance(self) -> "AccountCreate":
        if self.normal_balance is None:
            self.normal_balance = DEFAULT_NORMAL_BALANCE[self.account_type]
        return self


class AccountOut(BaseModel):
    """Chart of Accounts response representation."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    company_id: str
    code: str
    name: str
    account_type: str
    sub_type: str | None = None
    normal_balance: str
    is_system: bool
    is_active: bool
    created_at: datetime
    updated_at: datetime
