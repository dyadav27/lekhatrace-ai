"""Company-scoped bank statements and human-reviewed reconciliations."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import (Boolean, CheckConstraint, Date, DateTime, ForeignKeyConstraint, Index, Integer,
                        JSON, String, Text, UniqueConstraint, text)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TenantMixin, TimestampMixin, new_uuid, utcnow


class BankAccount(TenantMixin, TimestampMixin, Base):
    __tablename__ = "bank_accounts"
    __table_args__ = TenantMixin.tenant_table_args(
        "bank_accounts",
        ForeignKeyConstraint(["company_id", "ledger_account_id"], ["accounts.company_id", "accounts.id"], name="fk_bank_account_ledger_company", ondelete="NO ACTION"),
        ForeignKeyConstraint(["company_id", "created_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_bank_account_creator_membership", ondelete="NO ACTION"),
        CheckConstraint("currency = 'INR'", name="ck_bank_accounts_currency_inr"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    bank_name: Mapped[str] = mapped_column(String(120), nullable=False)
    account_identifier_masked: Mapped[str] = mapped_column(String(32), nullable=False)
    ifsc: Mapped[str | None] = mapped_column(String(11), nullable=True)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    ledger_account_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)


class BankStatementImportBatch(TenantMixin, Base):
    __tablename__ = "bank_statement_import_batches"
    __table_args__ = TenantMixin.tenant_table_args(
        "bank_statement_import_batches",
        UniqueConstraint("company_id", "bank_account_id", "source_sha256", name="uq_bank_batch_account_hash"),
        TenantMixin.tenant_fk("bank_account_id", "bank_accounts", ondelete="RESTRICT", name="fk_bank_batch_account_company"),
        ForeignKeyConstraint(["company_id", "created_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_bank_batch_creator_membership", ondelete="NO ACTION"),
        CheckConstraint("status IN ('PREVIEW','IMPORTED','FAILED')", name="ck_bank_batch_status"),
        CheckConstraint("row_count >= 0 AND valid_row_count >= 0 AND invalid_row_count >= 0", name="ck_bank_batch_row_counts"),
        Index("ix_bank_batches_company_created", "company_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    bank_account_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source_storage_key: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PREVIEW")
    columns_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    mapping_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    preview_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    valid_row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    invalid_row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    debit_total_paise: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    credit_total_paise: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    import_result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    statement_start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    statement_end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    imported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BankTransaction(TenantMixin, Base):
    __tablename__ = "bank_transactions"
    __table_args__ = TenantMixin.tenant_table_args(
        "bank_transactions",
        UniqueConstraint("company_id", "batch_id", "source_row_number", name="uq_bank_transaction_batch_row"),
        TenantMixin.tenant_fk("bank_account_id", "bank_accounts", ondelete="RESTRICT", name="fk_bank_transaction_account_company"),
        TenantMixin.tenant_fk("batch_id", "bank_statement_import_batches", ondelete="RESTRICT", name="fk_bank_transaction_batch_company"),
        CheckConstraint("debit_paise >= 0 AND credit_paise >= 0", name="ck_bank_transaction_amounts_nonnegative"),
        CheckConstraint("NOT (debit_paise > 0 AND credit_paise > 0)", name="ck_bank_transaction_one_sided"),
        CheckConstraint("signed_amount_paise = credit_paise - debit_paise", name="ck_bank_transaction_signed_amount"),
        CheckConstraint("currency = 'INR'", name="ck_bank_transaction_currency_inr"),
        CheckConstraint("status IN ('UNMATCHED','RECONCILED','IGNORED','NEEDS_INVESTIGATION','DUPLICATE_CANDIDATE')", name="ck_bank_transaction_status"),
        Index("ix_bank_txn_company_account_date", "company_id", "bank_account_id", "transaction_date"),
        Index("ix_bank_txn_company_reference", "company_id", "reference_number"),
        Index("uq_bank_txn_reference_fingerprint", "company_id", "bank_account_id", "reference_fingerprint", unique=True,
              sqlite_where=text("reference_fingerprint IS NOT NULL"), postgresql_where=text("reference_fingerprint IS NOT NULL")),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    bank_account_id: Mapped[str] = mapped_column(String(36), nullable=False)
    batch_id: Mapped[str] = mapped_column(String(36), nullable=False)
    transaction_date: Mapped[date] = mapped_column(Date, nullable=False)
    value_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    reference_number: Mapped[str | None] = mapped_column(String(160), nullable=True)
    debit_paise: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    credit_paise: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    signed_amount_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    running_balance_paise: Mapped[int | None] = mapped_column(Integer, nullable=True)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    source_row_number: Mapped[int] = mapped_column(Integer, nullable=False)
    source_data_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    reference_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="UNMATCHED")
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class BankReconciliationCandidate(TenantMixin, Base):
    __tablename__ = "bank_reconciliation_candidates"
    __table_args__ = TenantMixin.tenant_table_args(
        "bank_reconciliation_candidates",
        UniqueConstraint("company_id", "transaction_id", "candidate_record_id", name="uq_bank_candidate_per_transaction"),
        TenantMixin.tenant_fk("transaction_id", "bank_transactions", ondelete="CASCADE", name="fk_bank_candidate_transaction_company"),
        TenantMixin.tenant_fk("candidate_record_id", "journal_entries", ondelete="RESTRICT", name="fk_bank_candidate_journal_company"),
        CheckConstraint("candidate_type = 'JOURNAL_ENTRY'", name="ck_bank_candidate_type"),
        CheckConstraint("score BETWEEN 0 AND 100", name="ck_bank_candidate_score"),
        CheckConstraint("status IN ('PROPOSED','CONFIRMED','REJECTED','STALE')", name="ck_bank_candidate_status"),
        Index("ix_bank_candidates_company_status", "company_id", "status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    transaction_id: Mapped[str] = mapped_column(String(36), nullable=False)
    candidate_type: Mapped[str] = mapped_column(String(32), nullable=False, default="JOURNAL_ENTRY")
    candidate_record_id: Mapped[str] = mapped_column(String(36), nullable=False)
    category: Mapped[str] = mapped_column(String(24), nullable=False)
    score: Mapped[int] = mapped_column(Integer, nullable=False)
    match_signals_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    score_breakdown_json: Mapped[dict[str, int]] = mapped_column(JSON, nullable=False, default=dict)
    amount_difference_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    date_difference_days: Mapped[int] = mapped_column(Integer, nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PROPOSED")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class BankReconciliation(TenantMixin, Base):
    __tablename__ = "bank_reconciliations"
    __table_args__ = TenantMixin.tenant_table_args(
        "bank_reconciliations",
        UniqueConstraint("company_id", "transaction_id", name="uq_bank_reconciliation_transaction"),
        TenantMixin.tenant_fk("transaction_id", "bank_transactions", ondelete="RESTRICT", name="fk_bank_reconciliation_transaction_company"),
        TenantMixin.tenant_fk("candidate_id", "bank_reconciliation_candidates", ondelete="RESTRICT", name="fk_bank_reconciliation_candidate_company"),
        TenantMixin.tenant_fk("candidate_record_id", "journal_entries", ondelete="RESTRICT", name="fk_bank_reconciliation_journal_company"),
        ForeignKeyConstraint(["company_id", "decided_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_bank_reconciliation_decider_membership", ondelete="NO ACTION"),
        CheckConstraint("status IN ('CONFIRMED','REOPENED','REVIEW_REQUIRED')", name="ck_bank_reconciliation_status"),
        Index("uq_bank_reconciliation_active_journal", "company_id", "candidate_record_id", unique=True,
              sqlite_where=text("status = 'CONFIRMED'"), postgresql_where=text("status = 'CONFIRMED'")),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    transaction_id: Mapped[str] = mapped_column(String(36), nullable=False)
    candidate_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    candidate_record_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    decided_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
