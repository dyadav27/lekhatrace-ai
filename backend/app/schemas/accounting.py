"""Accounting intelligence and human decision request schemas."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DraftVoucherCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vendor_id: str | None = None
    account_mappings: dict[str, str] = Field(default_factory=dict)
    gst_treatment: Literal["ELIGIBLE", "INELIGIBLE", "UNASSESSED"] = "UNASSESSED"

    @field_validator("account_mappings")
    @classmethod
    def limit_account_mappings(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 500:
            raise ValueError("At most 500 line classifications may be supplied.")
        return value


class VoucherDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["APPROVED", "REJECTED"]
    comments: str | None = Field(default=None, max_length=2000)

    @field_validator("comments")
    @classmethod
    def clean_comments(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class InvoiceLineClassificationDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["ACCEPTED", "REJECTED", "MANUAL_OVERRIDE"]
    account_id: str | None = None
