"""Validated mutations for operational work management."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class WorkItemUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["OPEN", "IN_PROGRESS", "WAITING_FOR_REVIEW", "BLOCKED", "RESOLVED", "DISMISSED"] | None = None
    priority: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"] | None = None
    assigned_user_id: str | None = Field(default=None, max_length=36)
    note: str | None = Field(default=None, min_length=1, max_length=1000)
    resolution_details: str | None = Field(default=None, max_length=1000)
