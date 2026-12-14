"""Inputs for GST registration and return-preparation workflow."""

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class GstRegistrationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gstin: str | None = Field(default=None, min_length=15, max_length=15)
    state_code: str | None = Field(default=None, min_length=2, max_length=2)
    display_name: str | None = Field(default=None, max_length=255)

    @field_validator("gstin")
    @classmethod
    def normalize_gstin(cls, value: str | None) -> str | None:
        return value.strip().upper() if value else value


class GstReturnPrepareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    registration_id: str = Field(min_length=1, max_length=36)
    tax_period: str = Field(pattern=r"^20\d{4}$")
    return_type: str = Field(pattern=r"^(GSTR1|GSTR3B)$")
    controlled_revision: bool = False


class GstReturnTransitionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = Field(pattern=r"^(SUBMIT_REVIEW|APPROVE|LOCK)$")
    comments: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def require_review_comment(self):
        if self.action in {"SUBMIT_REVIEW", "APPROVE"} and len((self.comments or "").strip()) < 3:
            raise ValueError("A review comment is required for submission and approval.")
        return self


class GstReturnIssueResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    issue_index: int = Field(ge=0)
    comments: str = Field(min_length=3, max_length=1000)

    @field_validator("comments")
    @classmethod
    def comment_not_blank(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 3:
            raise ValueError("An acknowledgement comment is required.")
        return value
