"""Validated user decisions for GST reconciliation and ITC review."""

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class GstMatchDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["CONFIRM", "REJECT", "MANUAL_MATCH", "REOPEN"]
    invoice_id: str | None = None
    reason: str = Field(min_length=3, max_length=1000)

    @field_validator("reason")
    @classmethod
    def reason_is_not_blank(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 3:
            raise ValueError("A review reason of at least three characters is required.")
        return value


class ItcDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    eligibility: Literal["ELIGIBLE", "INELIGIBLE", "PARTIALLY_ELIGIBLE", "PENDING_REVIEW"]
    eligible_amount: Decimal | None = None
    reason: str = Field(min_length=3, max_length=1000)

    @field_validator("reason")
    @classmethod
    def reason_is_not_blank(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 3:
            raise ValueError("A review reason of at least three characters is required.")
        return value

    @field_validator("eligible_amount")
    @classmethod
    def amount_is_finite_nonnegative(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and (not value.is_finite() or value < 0):
            raise ValueError("Eligible amount must be a finite nonnegative amount.")
        return value
