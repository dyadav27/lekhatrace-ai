"""Add private bank statement imports and human-reviewed reconciliation."""

from alembic import op
import sqlalchemy as sa


revision = "0009_bank_statement_reconciliation"
down_revision = "0008_invoice_line_classifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "bank_accounts",
        sa.Column("id", sa.String(36), nullable=False), sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("display_name", sa.String(120), nullable=False), sa.Column("bank_name", sa.String(120), nullable=False),
        sa.Column("account_identifier_masked", sa.String(32), nullable=False), sa.Column("ifsc", sa.String(11)),
        sa.Column("currency", sa.String(3), nullable=False), sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("ledger_account_id", sa.String(36)), sa.Column("created_by_user_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False), sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id", "ledger_account_id"], ["accounts.company_id", "accounts.id"], name="fk_bank_account_ledger_company", ondelete="NO ACTION"),
        sa.ForeignKeyConstraint(["company_id", "created_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_bank_account_creator_membership", ondelete="NO ACTION"),
        sa.PrimaryKeyConstraint("id"), sa.UniqueConstraint("company_id", "id", name="uq_bank_accounts_company_id_id"),
        sa.CheckConstraint("currency = 'INR'", name="ck_bank_accounts_currency_inr"),
    )
    op.create_index("ix_bank_accounts_company_id", "bank_accounts", ["company_id"])

    op.create_table(
        "bank_statement_import_batches",
        sa.Column("id", sa.String(36), nullable=False), sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("bank_account_id", sa.String(36), nullable=False), sa.Column("created_by_user_id", sa.String(36), nullable=False),
        sa.Column("original_filename", sa.String(255), nullable=False), sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("source_storage_key", sa.String(500), nullable=False), sa.Column("status", sa.String(16), nullable=False),
        sa.Column("columns_json", sa.JSON(), nullable=False), sa.Column("mapping_json", sa.JSON(), nullable=False),
        sa.Column("preview_json", sa.JSON(), nullable=False), sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("valid_row_count", sa.Integer(), nullable=False), sa.Column("invalid_row_count", sa.Integer(), nullable=False),
        sa.Column("debit_total_paise", sa.Integer(), nullable=False), sa.Column("credit_total_paise", sa.Integer(), nullable=False),
        sa.Column("import_result_json", sa.JSON()), sa.Column("statement_start_date", sa.Date()),
        sa.Column("statement_end_date", sa.Date()), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("imported_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id", "bank_account_id"], ["bank_accounts.company_id", "bank_accounts.id"], name="fk_bank_batch_account_company", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["company_id", "created_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_bank_batch_creator_membership", ondelete="NO ACTION"),
        sa.PrimaryKeyConstraint("id"), sa.UniqueConstraint("company_id", "id", name="uq_bank_statement_import_batches_company_id_id"),
        sa.UniqueConstraint("company_id", "bank_account_id", "source_sha256", name="uq_bank_batch_account_hash"),
        sa.CheckConstraint("status IN ('PREVIEW','IMPORTED','FAILED')", name="ck_bank_batch_status"),
        sa.CheckConstraint("row_count >= 0 AND valid_row_count >= 0 AND invalid_row_count >= 0", name="ck_bank_batch_row_counts"),
    )
    op.create_index("ix_bank_batches_company_created", "bank_statement_import_batches", ["company_id", "created_at"])
    op.create_index("ix_bank_statement_import_batches_company_id", "bank_statement_import_batches", ["company_id"])

    op.create_table(
        "bank_transactions",
        sa.Column("id", sa.String(36), nullable=False), sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("bank_account_id", sa.String(36), nullable=False), sa.Column("batch_id", sa.String(36), nullable=False),
        sa.Column("transaction_date", sa.Date(), nullable=False), sa.Column("value_date", sa.Date()),
        sa.Column("description", sa.Text(), nullable=False), sa.Column("reference_number", sa.String(160)),
        sa.Column("debit_paise", sa.Integer(), nullable=False), sa.Column("credit_paise", sa.Integer(), nullable=False),
        sa.Column("signed_amount_paise", sa.Integer(), nullable=False), sa.Column("running_balance_paise", sa.Integer()),
        sa.Column("currency", sa.String(3), nullable=False), sa.Column("source_row_number", sa.Integer(), nullable=False),
        sa.Column("source_data_json", sa.JSON(), nullable=False), sa.Column("reference_fingerprint", sa.String(64)),
        sa.Column("status", sa.String(32), nullable=False), sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id", "bank_account_id"], ["bank_accounts.company_id", "bank_accounts.id"], name="fk_bank_transaction_account_company", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["company_id", "batch_id"], ["bank_statement_import_batches.company_id", "bank_statement_import_batches.id"], name="fk_bank_transaction_batch_company", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"), sa.UniqueConstraint("company_id", "id", name="uq_bank_transactions_company_id_id"),
        sa.UniqueConstraint("company_id", "batch_id", "source_row_number", name="uq_bank_transaction_batch_row"),
        sa.CheckConstraint("debit_paise >= 0 AND credit_paise >= 0", name="ck_bank_transaction_amounts_nonnegative"),
        sa.CheckConstraint("NOT (debit_paise > 0 AND credit_paise > 0)", name="ck_bank_transaction_one_sided"),
        sa.CheckConstraint("signed_amount_paise = credit_paise - debit_paise", name="ck_bank_transaction_signed_amount"),
        sa.CheckConstraint("currency = 'INR'", name="ck_bank_transaction_currency_inr"),
        sa.CheckConstraint("status IN ('UNMATCHED','RECONCILED','IGNORED','NEEDS_INVESTIGATION','DUPLICATE_CANDIDATE')", name="ck_bank_transaction_status"),
    )
    op.create_index("ix_bank_transactions_company_id", "bank_transactions", ["company_id"])
    op.create_index("ix_bank_txn_company_account_date", "bank_transactions", ["company_id", "bank_account_id", "transaction_date"])
    op.create_index("ix_bank_txn_company_reference", "bank_transactions", ["company_id", "reference_number"])
    op.create_index("uq_bank_txn_reference_fingerprint", "bank_transactions", ["company_id", "bank_account_id", "reference_fingerprint"], unique=True, sqlite_where=sa.text("reference_fingerprint IS NOT NULL"), postgresql_where=sa.text("reference_fingerprint IS NOT NULL"))

    op.create_table(
        "bank_reconciliation_candidates",
        sa.Column("id", sa.String(36), nullable=False), sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("transaction_id", sa.String(36), nullable=False), sa.Column("candidate_type", sa.String(32), nullable=False),
        sa.Column("candidate_record_id", sa.String(36), nullable=False), sa.Column("category", sa.String(24), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False), sa.Column("match_signals_json", sa.JSON(), nullable=False),
        sa.Column("amount_difference_paise", sa.Integer(), nullable=False), sa.Column("date_difference_days", sa.Integer(), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False), sa.Column("status", sa.String(24), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id", "transaction_id"], ["bank_transactions.company_id", "bank_transactions.id"], name="fk_bank_candidate_transaction_company", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id", "candidate_record_id"], ["journal_entries.company_id", "journal_entries.id"], name="fk_bank_candidate_journal_company", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"), sa.UniqueConstraint("company_id", "id", name="uq_bank_reconciliation_candidates_company_id_id"),
        sa.UniqueConstraint("company_id", "transaction_id", "candidate_record_id", name="uq_bank_candidate_per_transaction"),
        sa.CheckConstraint("candidate_type = 'JOURNAL_ENTRY'", name="ck_bank_candidate_type"),
        sa.CheckConstraint("score BETWEEN 0 AND 100", name="ck_bank_candidate_score"),
        sa.CheckConstraint("status IN ('PROPOSED','CONFIRMED','REJECTED','STALE')", name="ck_bank_candidate_status"),
    )
    op.create_index("ix_bank_reconciliation_candidates_company_id", "bank_reconciliation_candidates", ["company_id"])
    op.create_index("ix_bank_candidates_company_status", "bank_reconciliation_candidates", ["company_id", "status"])

    op.create_table(
        "bank_reconciliations",
        sa.Column("id", sa.String(36), nullable=False), sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("transaction_id", sa.String(36), nullable=False), sa.Column("candidate_id", sa.String(36)),
        sa.Column("candidate_record_id", sa.String(36)),
        sa.Column("status", sa.String(24), nullable=False), sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("decided_by_user_id", sa.String(36), nullable=False), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id", "transaction_id"], ["bank_transactions.company_id", "bank_transactions.id"], name="fk_bank_reconciliation_transaction_company", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["company_id", "candidate_id"], ["bank_reconciliation_candidates.company_id", "bank_reconciliation_candidates.id"], name="fk_bank_reconciliation_candidate_company", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["company_id", "candidate_record_id"], ["journal_entries.company_id", "journal_entries.id"], name="fk_bank_reconciliation_journal_company", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["company_id", "decided_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_bank_reconciliation_decider_membership", ondelete="NO ACTION"),
        sa.PrimaryKeyConstraint("id"), sa.UniqueConstraint("company_id", "id", name="uq_bank_reconciliations_company_id_id"),
        sa.UniqueConstraint("company_id", "transaction_id", name="uq_bank_reconciliation_transaction"),
        sa.CheckConstraint("status IN ('CONFIRMED','REOPENED','REVIEW_REQUIRED')", name="ck_bank_reconciliation_status"),
    )
    op.create_index("ix_bank_reconciliations_company_id", "bank_reconciliations", ["company_id"])
    op.create_index("uq_bank_reconciliation_active_journal", "bank_reconciliations", ["company_id", "candidate_record_id"], unique=True, sqlite_where=sa.text("status = 'CONFIRMED'"), postgresql_where=sa.text("status = 'CONFIRMED'"))


def downgrade() -> None:
    op.drop_index("uq_bank_reconciliation_active_journal", table_name="bank_reconciliations")
    op.drop_table("bank_reconciliations")
    op.drop_table("bank_reconciliation_candidates")
    op.drop_table("bank_transactions")
    op.drop_table("bank_statement_import_batches")
    op.drop_table("bank_accounts")
