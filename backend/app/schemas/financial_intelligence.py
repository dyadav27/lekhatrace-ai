"""Validated inputs for financial finding investigation actions."""

from typing import Literal

from pydantic import BaseModel, Field


class FindingAction(BaseModel):
    action: Literal["INVESTIGATE", "RESOLVE", "DISMISS", "REOPEN", "ASSIGN", "NOTE"]
    explanation: str | None = Field(default=None, max_length=4000)
    assigned_user_id: str | None = None


class ExplanationOutput(BaseModel):
    what_detected: str = Field(min_length=1, max_length=500)
    why_it_matters: str = Field(min_length=1, max_length=1000)
    supporting_record_ids: list[str] = Field(min_length=1, max_length=20)
    next_steps: list[str] = Field(min_length=1, max_length=8)
    limitations: str = Field(min_length=1, max_length=1000)
