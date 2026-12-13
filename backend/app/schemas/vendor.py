"""Vendor master request and response schemas."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.decimal_utils import validate_gstin
from app.models.vendor import VendorStatus


class VendorCreate(BaseModel):
    """Create a tenant-scoped supplier/vendor master record."""

    legal_name: str = Field(min_length=1, max_length=255)
    trade_name: str | None = Field(default=None, max_length=255)
    gstin: str | None = Field(default=None, max_length=15)
    pan: str | None = Field(default=None, max_length=10)
    state_code: str | None = Field(default=None, max_length=2)
    default_expense_account_id: str | None = None
    msme_udyam_no: str | None = Field(default=None, max_length=32)
    status: VendorStatus = VendorStatus.ACTIVE

    @field_validator("legal_name")
    @classmethod
    def strip_legal_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("legal_name cannot be blank.")
        return cleaned

    @field_validator("trade_name", "msme_udyam_no", "default_expense_account_id")
    @classmethod
    def clean_optional_strings(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("gstin")
    @classmethod
    def check_gstin(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().upper()
        if not normalized:
            return None
        if not validate_gstin(normalized):
            raise ValueError(
                "Invalid Indian GSTIN (must be 15 chars with valid state code and mod-36 check digit)."
            )
        return normalized

    @field_validator("pan")
    @classmethod
    def clean_pan(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().upper()
        return cleaned or None

    @field_validator("state_code")
    @classmethod
    def clean_state_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def populate_from_gstin(self) -> "VendorCreate":
        if self.gstin:
            if not self.state_code:
                self.state_code = self.gstin[:2]
            elif self.state_code != self.gstin[:2]:
                raise ValueError("state_code must match the first 2 digits of gstin.")
            if not self.pan:
                self.pan = self.gstin[2:12]
        return self


class VendorOut(BaseModel):
    """Vendor master response representation."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    company_id: str
    legal_name: str
    trade_name: str | None = None
    gstin: str | None = None
    pan: str | None = None
    state_code: str | None = None
    default_expense_account_id: str | None = None
    msme_udyam_no: str | None = None
    status: str
    created_at: datetime
    updated_at: datetime
