"""Strict inputs and validated interpretation schemas for the accounting copilot."""

from datetime import date
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CopilotIntent(StrEnum):
    LIST_INVOICES = "LIST_INVOICES"
    GET_INVOICE_DETAILS = "GET_INVOICE_DETAILS"
    EXPLAIN_INVOICE_STATUS = "EXPLAIN_INVOICE_STATUS"
    LIST_PENDING_REVIEWS = "LIST_PENDING_REVIEWS"
    LIST_VOUCHERS = "LIST_VOUCHERS"
    EXPLAIN_VOUCHER_STATUS = "EXPLAIN_VOUCHER_STATUS"
    LIST_GST_EXCEPTIONS = "LIST_GST_EXCEPTIONS"
    GET_GST_SUMMARY = "GET_GST_SUMMARY"
    GET_GST_RETURN_PERIOD_STATUS = "GET_GST_RETURN_PERIOD_STATUS"
    GET_GSTR1_RETURN_SUMMARY = "GET_GSTR1_RETURN_SUMMARY"
    GET_GSTR3B_RETURN_SUMMARY = "GET_GSTR3B_RETURN_SUMMARY"
    LIST_GST_RETURN_ISSUES = "LIST_GST_RETURN_ISSUES"
    GET_GST_RETURN_PREPARATION_HISTORY = "GET_GST_RETURN_PREPARATION_HISTORY"
    LIST_FINANCIAL_FINDINGS = "LIST_FINANCIAL_FINDINGS"
    EXPLAIN_FINANCIAL_FINDING = "EXPLAIN_FINANCIAL_FINDING"
    LIST_WORKFLOWS = "LIST_WORKFLOWS"
    EXPLAIN_WORKFLOW = "EXPLAIN_WORKFLOW"
    LIST_OPERATIONAL_WORK = "LIST_OPERATIONAL_WORK"
    EXPLAIN_OPERATIONAL_WORK = "EXPLAIN_OPERATIONAL_WORK"
    GET_TRIAL_BALANCE = "GET_TRIAL_BALANCE"
    GET_PROFIT_AND_LOSS = "GET_PROFIT_AND_LOSS"
    GET_BALANCE_SHEET = "GET_BALANCE_SHEET"
    GET_GENERAL_LEDGER = "GET_GENERAL_LEDGER"
    GET_CASH_BANK_SUMMARY = "GET_CASH_BANK_SUMMARY"
    GET_EXPENSE_SUMMARY = "GET_EXPENSE_SUMMARY"
    LIST_UNMATCHED_BANK_TRANSACTIONS = "LIST_UNMATCHED_BANK_TRANSACTIONS"
    GET_BANK_TRANSACTION_DETAILS = "GET_BANK_TRANSACTION_DETAILS"
    LIST_BANK_RECONCILIATION_CANDIDATES = "LIST_BANK_RECONCILIATION_CANDIDATES"
    GET_BANK_RECONCILIATION_SUMMARY = "GET_BANK_RECONCILIATION_SUMMARY"
    LIST_BANK_DUPLICATE_FINDINGS = "LIST_BANK_DUPLICATE_FINDINGS"
    LIST_BANK_FINANCIAL_FINDINGS = "LIST_BANK_FINANCIAL_FINDINGS"
    EXPLAIN_BANK_RECONCILIATION_STATUS = "EXPLAIN_BANK_RECONCILIATION_STATUS"
    ACTION_REQUEST = "ACTION_REQUEST"
    CLARIFY_REQUEST = "CLARIFY_REQUEST"
    UNSUPPORTED_REQUEST = "UNSUPPORTED_REQUEST"


class CopilotRequestedAction(StrEnum):
    ACCEPT_CLASSIFICATION = "ACCEPT_CLASSIFICATION"
    DECIDE_ITC = "DECIDE_ITC"
    RESOLVE_GST_MATCH = "RESOLVE_GST_MATCH"
    APPROVE_VOUCHER = "APPROVE_VOUCHER"
    POST_JOURNAL = "POST_JOURNAL"
    REVERSE_JOURNAL = "REVERSE_JOURNAL"
    DELETE_INVOICE = "DELETE_INVOICE"
    CONFIRM_BANK_MATCH = "CONFIRM_BANK_MATCH"


class CopilotIntentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent: CopilotIntent
    entity_type: str | None = Field(default=None, max_length=40)
    operation: str | None = Field(default=None, max_length=64)
    date_from: date | None = None
    date_to: date | None = None
    as_of_date: date | None = None
    vendor_filter: str | None = Field(default=None, max_length=120)
    invoice_id: str | None = Field(default=None, max_length=36)
    invoice_number: str | None = Field(default=None, max_length=100)
    finding_id: str | None = Field(default=None, max_length=36)
    workflow_id: str | None = Field(default=None, max_length=36)
    operational_work_item_id: str | None = Field(default=None, max_length=36)
    voucher_id: str | None = Field(default=None, max_length=36)
    bank_transaction_id: str | None = Field(default=None, max_length=36)
    bank_account_id: str | None = Field(default=None, max_length=36)
    batch_id: str | None = Field(default=None, max_length=36)
    return_preparation_id: str | None = Field(default=None, max_length=36)
    tax_period: str | None = Field(default=None, pattern=r"^20\d{4}$")
    return_type_filter: str | None = Field(default=None, pattern=r"^(GSTR1|GSTR3B)$")
    direction: str | None = Field(default=None, max_length=8)
    account_filter: str | None = Field(default=None, max_length=64)
    status_filter: str | None = Field(default=None, max_length=32)
    severity_filter: str | None = Field(default=None, max_length=16)
    grouping: str | None = Field(default=None, max_length=32)
    comparison_period: str | None = Field(default=None, max_length=32)
    requested_fields: list[str] = Field(default_factory=list, max_length=12)
    requested_action: CopilotRequestedAction | None = None
    requires_clarification: bool = False
    clarification: str | None = Field(default=None, max_length=400)

    @model_validator(mode="after")
    def validate_period(self):
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from must be on or before date_to.")
        if self.direction is not None and self.direction not in {"DEBIT", "CREDIT"}:
            raise ValueError("direction must be DEBIT or CREDIT.")
        if self.intent == CopilotIntent.ACTION_REQUEST and self.requested_action is None:
            raise ValueError("Action requests must identify one supported consequential action.")
        return self


class CopilotConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(default="New conversation", min_length=1, max_length=160)


class CopilotMessageCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=1, max_length=2000)
    client_message_id: str | None = Field(default=None, min_length=8, max_length=64)


class CopilotMessageOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    role: str
    content: str
    intent: dict = Field(default_factory=dict)
    metadata: dict = Field(default_factory=dict)
    created_at: str


class CopilotToolResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool_name: str
    status: str
    summary: str = Field(max_length=1000)
    records: list[dict] = Field(default_factory=list, max_length=50)
    sources: list[dict] = Field(default_factory=list, max_length=100)
    warnings: list[str] = Field(default_factory=list, max_length=20)
