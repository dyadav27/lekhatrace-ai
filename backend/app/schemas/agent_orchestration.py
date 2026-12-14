"""Strict public schemas for persisted accounting-agent orchestration."""
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field


class AgentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workflow_id: str = Field(min_length=36, max_length=36)
    document_id: str = Field(min_length=36, max_length=36)
    invoice_id: str | None = Field(default=None, max_length=36)


class AgentArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_type: Literal["DOCUMENT_FACTS", "VENDOR_MATCH_PROPOSAL", "ACCOUNT_CLASSIFICATION_PROPOSAL", "GST_VALIDATION_RESULT", "RECONCILIATION_ANALYSIS", "FINANCIAL_EXCEPTION_ANALYSIS", "WORKFLOW_SUMMARY"]
    verified_facts: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    interpretations: list[str] = Field(default_factory=list, max_length=30)
    missing_information: list[str] = Field(default_factory=list, max_length=30)
    recommendations: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    source_references: list[dict[str, str]] = Field(default_factory=list, max_length=100)
    evidence_references: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    confidence_dimensions: dict[str, Literal["HIGH", "MEDIUM", "LOW", "INSUFFICIENT_EVIDENCE", "CONFLICTING_EVIDENCE", "NOT_APPLICABLE"]] = Field(default_factory=dict)
    validation_status: Literal["VALIDATED", "REVIEW_REQUIRED", "REJECTED"]
    human_review_status: Literal["NOT_REQUIRED", "PENDING", "ACKNOWLEDGED", "REJECTED"]
    provider_name: str = "deterministic"
    model_name: str | None = None


class TaskAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str = Field(min_length=36, max_length=36)
