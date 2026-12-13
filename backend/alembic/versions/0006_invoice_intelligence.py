"""Add company-scoped processing jobs and review history."""

from alembic import op
import sqlalchemy as sa

revision = "0006_invoice_intelligence"
down_revision = "0005_upload_cleanup"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("invoices") as batch_op:
        batch_op.add_column(sa.Column("buyer_name_extracted", sa.String(255), nullable=True))
        batch_op.add_column(sa.Column("supplier_address_extracted", sa.String(500), nullable=True))
        batch_op.add_column(sa.Column("supplier_state_extracted", sa.String(100), nullable=True))
        batch_op.add_column(sa.Column("supplier_contact_extracted", sa.String(255), nullable=True))
        batch_op.add_column(sa.Column("buyer_address_extracted", sa.String(500), nullable=True))
        batch_op.add_column(sa.Column("buyer_state_extracted", sa.String(100), nullable=True))
        batch_op.add_column(sa.Column("document_type", sa.String(32), nullable=True))
        batch_op.add_column(sa.Column("purchase_order_number", sa.String(100), nullable=True))
        batch_op.add_column(sa.Column("reverse_charge", sa.Boolean(), nullable=True))
        batch_op.add_column(sa.Column("payment_terms", sa.String(255), nullable=True))
        batch_op.add_column(sa.Column("place_of_supply_extracted", sa.String(100), nullable=True))
        batch_op.add_column(sa.Column("other_charges", sa.BigInteger(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("discount_amount", sa.BigInteger(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("amount_payable", sa.BigInteger(), nullable=True))
        batch_op.create_check_constraint("ck_invoices_nonnegative_amounts", "taxable_amount >= 0 AND cgst_amount >= 0 AND sgst_amount >= 0 AND igst_amount >= 0 AND cess_amount >= 0 AND total_amount >= 0 AND other_charges >= 0 AND discount_amount >= 0")
    with op.batch_alter_table("invoice_line_items") as batch_op:
        batch_op.add_column(sa.Column("unit", sa.String(32), nullable=True))
        batch_op.add_column(sa.Column("discount_amount", sa.BigInteger(), nullable=False, server_default="0"))
        batch_op.create_check_constraint("ck_invoice_lines_discount_nonnegative", "discount_amount >= 0")

    op.create_table(
        "invoice_processing_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("document_id", sa.String(36), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("engine_name", sa.String(80)),
        sa.Column("pages_json", sa.JSON(), nullable=False),
        sa.Column("extraction_json", sa.JSON(), nullable=False),
        sa.Column("validation_json", sa.JSON(), nullable=False),
        sa.Column("error_code", sa.String(64)),
        sa.Column("error_message", sa.Text()),
        sa.Column("requested_by_user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("company_id", "id", name="uq_invoice_processing_jobs_company_id_id"),
        sa.ForeignKeyConstraint(["company_id", "document_id"], ["documents.company_id", "documents.id"], name="fk_processing_jobs_document_company", ondelete="CASCADE"),
        sa.CheckConstraint("status IN ('QUEUED','PROCESSING','EXTRACTED','NEEDS_REVIEW','REVIEWED','FAILED')", name="ck_processing_jobs_status"),
    )
    op.create_index("ix_invoice_processing_jobs_company_id", "invoice_processing_jobs", ["company_id"])
    op.create_index("ix_invoice_processing_jobs_document_id", "invoice_processing_jobs", ["document_id"])
    op.create_index(
        "uq_invoice_processing_active_document", "invoice_processing_jobs",
        ["company_id", "document_id"], unique=True,
        sqlite_where=sa.text("status IN ('QUEUED','PROCESSING','EXTRACTED','NEEDS_REVIEW','REVIEWED')"),
        postgresql_where=sa.text("status IN ('QUEUED','PROCESSING','EXTRACTED','NEEDS_REVIEW','REVIEWED')"),
    )
    op.create_table(
        "invoice_review_history",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("processing_job_id", sa.String(36), nullable=False),
        sa.Column("reviewed_by_user_id", sa.String(36), nullable=False),
        sa.Column("changes_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("company_id", "id", name="uq_invoice_review_history_company_id_id"),
        sa.ForeignKeyConstraint(["company_id", "processing_job_id"], ["invoice_processing_jobs.company_id", "invoice_processing_jobs.id"], name="fk_review_history_job_company", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id", "reviewed_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_review_history_reviewer_membership", ondelete="NO ACTION"),
    )
    op.create_index("ix_invoice_review_history_company_id", "invoice_review_history", ["company_id"])
    op.create_index("ix_invoice_review_history_job_created", "invoice_review_history", ["company_id", "processing_job_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_invoice_review_history_job_created", table_name="invoice_review_history")
    op.drop_index("ix_invoice_review_history_company_id", table_name="invoice_review_history")
    op.drop_table("invoice_review_history")
    op.drop_index("uq_invoice_processing_active_document", table_name="invoice_processing_jobs")
    op.drop_index("ix_invoice_processing_jobs_document_id", table_name="invoice_processing_jobs")
    op.drop_index("ix_invoice_processing_jobs_company_id", table_name="invoice_processing_jobs")
    op.drop_table("invoice_processing_jobs")
    with op.batch_alter_table("invoice_line_items") as batch_op:
        batch_op.drop_constraint("ck_invoice_lines_discount_nonnegative", type_="check")
        batch_op.drop_column("discount_amount")
        batch_op.drop_column("unit")
    with op.batch_alter_table("invoices") as batch_op:
        batch_op.drop_constraint("ck_invoices_nonnegative_amounts", type_="check")
        batch_op.create_check_constraint("ck_invoices_nonnegative_amounts", "taxable_amount >= 0 AND cgst_amount >= 0 AND sgst_amount >= 0 AND igst_amount >= 0 AND cess_amount >= 0 AND total_amount >= 0")
        for name in ("amount_payable", "discount_amount", "other_charges", "place_of_supply_extracted", "payment_terms", "reverse_charge", "purchase_order_number", "document_type", "buyer_state_extracted", "buyer_address_extracted", "supplier_contact_extracted", "supplier_state_extracted", "supplier_address_extracted", "buyer_name_extracted"):
            batch_op.drop_column(name)
