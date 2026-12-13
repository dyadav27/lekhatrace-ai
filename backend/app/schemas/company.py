"""Company tenant request and response schemas."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.decimal_utils import validate_gstin


class CompanyCreate(BaseModel):
    """Create a new tenant company and assign the creator as OWNER."""

    name: str = Field(min_length=2, max_length=255)
    gstin: str = Field(min_length=15, max_length=15)
    fiscal_year_start: int = Field(default=4, ge=1, le=12)
    pan: str | None = Field(default=None, min_length=10, max_length=10)
    state_code: str | None = Field(default=None, min_length=2, max_length=2)

    @field_validator("gstin")
    @classmethod
    def check_gstin(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not validate_gstin(normalized):
            raise ValueError(
                "Invalid Indian GSTIN (must be 15 chars with valid state code and mod-36 check digit)."
            )
        return normalized

    @field_validator("pan")
    @classmethod
    def normalize_pan(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip().upper()

    @field_validator("state_code")
    @classmethod
    def normalize_state_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip()

    @model_validator(mode="after")
    def populate_from_gstin(self) -> "CompanyCreate":
        if not self.state_code:
            self.state_code = self.gstin[:2]
        elif self.state_code != self.gstin[:2]:
            raise ValueError("state_code must match the first 2 digits of gstin.")
        if not self.pan:
            self.pan = self.gstin[2:12]
        return self


class CompanyOut(BaseModel):
    """Company representation optionally enriched with the current user's role."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    gstin: str
    pan: str | None = None
    state_code: str
    fiscal_year_start: int
    is_demo: bool
    is_active: bool
    role: str | None = None
    created_at: datetime
    updated_at: datetime
