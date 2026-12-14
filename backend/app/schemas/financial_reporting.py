"""Validated financial report and natural-language intent schemas."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


ReportType = Literal["TRIAL_BALANCE", "PROFIT_AND_LOSS", "BALANCE_SHEET", "GENERAL_LEDGER", "CASH_BANK_SUMMARY"]


class AssistantQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=4, max_length=2000)
    explain_with_ai: bool = False


class InterpretedReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supported: bool
    clarification: str | None = Field(default=None, max_length=500)
    report_type: ReportType | None = None
    start_date: date | None = None
    end_date: date | None = None
    as_of_date: date | None = None
    account_filter: str | None = Field(default=None, max_length=64)
    comparison_period: Literal["PREVIOUS_EQUIVALENT"] | None = None
    grouping: Literal["ACCOUNT", "CATEGORY"] = "ACCOUNT"
