"""Add tenant-scoped invoice line accounting classifications."""

from alembic import op
import sqlalchemy as sa


revision = "0008_invoice_line_classifications"
down_revision = "0007_accounting_drafts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "invoice_line_classifications",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("invoice_line_id", sa.String(36), nullable=False),
        sa.Column("recommended_account_id", sa.String(36), nullable=True),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("evidence_json", sa.JSON(), nullable=False),
        sa.Column("confidence", sa.Numeric(5, 4), nullable=True),
        sa.Column("recommendation_source", sa.String(32), nullable=False),
        sa.Column("provider_name", sa.String(64), nullable=True),
        sa.Column("model_name", sa.String(100), nullable=True),
        sa.Column("decision", sa.String(32), nullable=True),
        sa.Column("decision_account_id", sa.String(36), nullable=True),
        sa.Column("decided_by_user_id", sa.String(36), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id", "invoice_line_id"], ["invoice_line_items.company_id", "invoice_line_items.id"], name="fk_line_classification_line_company", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id", "recommended_account_id"], ["accounts.company_id", "accounts.id"], name="fk_line_classification_recommended_account_company", ondelete="NO ACTION"),
        sa.ForeignKeyConstraint(["company_id", "decision_account_id"], ["accounts.company_id", "accounts.id"], name="fk_line_classification_decision_account_company", ondelete="NO ACTION"),
        sa.ForeignKeyConstraint(["company_id", "decided_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_line_classification_decider_membership", ondelete="NO ACTION"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "id", name="uq_invoice_line_classifications_company_id_id"),
        sa.UniqueConstraint("company_id", "invoice_line_id", name="uq_line_classification_company_line"),
        sa.CheckConstraint("confidence IS NULL OR (confidence >= 0 AND confidence <= 1)", name="ck_line_classification_confidence"),
        sa.CheckConstraint("recommendation_source IN ('AI','DETERMINISTIC','INSUFFICIENT_EVIDENCE')", name="ck_line_classification_source"),
        sa.CheckConstraint("decision IS NULL OR decision IN ('ACCEPTED','REJECTED','MANUAL_OVERRIDE')", name="ck_line_classification_decision"),
    )
    op.create_index("ix_invoice_line_classifications_company_id", "invoice_line_classifications", ["company_id"])


def downgrade() -> None:
    op.drop_index("ix_invoice_line_classifications_company_id", table_name="invoice_line_classifications")
    op.drop_table("invoice_line_classifications")
