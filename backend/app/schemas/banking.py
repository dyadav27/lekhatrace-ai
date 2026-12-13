"""Validation schemas for statement import and human bank reconciliation."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class BankAccountUpsert(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1, max_length=120)
    bank_name: str = Field(min_length=1, max_length=120)
    account_identifier: str = Field(min_length=4, max_length=64)
    ifsc: str | None = Field(default=None, max_length=11)
    currency: Literal["INR"] = "INR"
    is_active: bool = True
    ledger_account_id: str | None = None

    @field_validator("display_name", "bank_name")
    @classmethod
    def clean_labels(cls, value: str) -> str:
        value = " ".join(value.strip().split())
        if not value:
            raise ValueError("This value is required.")
        return value

    @field_validator("account_identifier")
    @classmethod
    def mask_identifier(cls, value: str) -> str:
        visible = "".join(character for character in value if character.isalnum())[-4:].upper()
        if len(visible) != 4:
            raise ValueError("Provide at least four identifier characters; only the last four are retained.")
        return f"•••• {visible}"

    @field_validator("ifsc")
    @classmethod
    def validate_ifsc(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        normalized = value.strip().upper()
        import re
        if not re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", normalized):
            raise ValueError("IFSC must have the standard 11-character format.")
        return normalized


class ColumnMappingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mapping: dict[str, str] = Field(max_length=9)


class BankReconciliationDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["CONFIRM", "REJECT", "IGNORE", "INVESTIGATE", "REOPEN"]
    candidate_id: str | None = None
    explanation: str | None = Field(default=None, max_length=2000)

    @field_validator("explanation")
    @classmethod
    def clean_explanation(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = " ".join(value.strip().split())
        return value or None
