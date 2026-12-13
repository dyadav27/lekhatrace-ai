"""Add idempotent invoice voucher drafts and source evidence links."""

from alembic import op
import sqlalchemy as sa

revision = "0007_accounting_drafts"
down_revision = "0006_invoice_intelligence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    duplicates = op.get_bind().execute(sa.text(
        "SELECT company_id, invoice_id FROM vouchers WHERE invoice_id IS NOT NULL "
        "GROUP BY company_id, invoice_id HAVING COUNT(*) > 1 LIMIT 1"
    )).first()
    if duplicates:
        raise RuntimeError("Duplicate vouchers already exist for an invoice; resolve them before applying migration 0007.")

    with op.batch_alter_table("vouchers") as batch:
        batch.add_column(sa.Column("vendor_id", sa.String(36), nullable=True))
        batch.add_column(sa.Column("vendor_match_confidence", sa.Numeric(5, 4), nullable=True))
        batch.add_column(sa.Column("gst_treatment", sa.String(24), nullable=False, server_default="UNASSESSED"))
        batch.create_foreign_key(
            "fk_vouchers_vendor_company", "vendors", ["company_id", "vendor_id"], ["company_id", "id"],
            ondelete="NO ACTION",
        )
        batch.create_check_constraint("ck_vouchers_gst_treatment", "gst_treatment IN ('UNASSESSED','ELIGIBLE','INELIGIBLE')")
        batch.create_check_constraint("ck_vouchers_vendor_confidence", "vendor_match_confidence IS NULL OR (vendor_match_confidence >= 0 AND vendor_match_confidence <= 1)")

    with op.batch_alter_table("voucher_lines") as batch:
        batch.add_column(sa.Column("source_invoice_line_id", sa.String(36), nullable=True))
        batch.add_column(sa.Column("source_evidence_json", sa.JSON(), nullable=False, server_default="{}"))
        batch.add_column(sa.Column("classification_reason", sa.Text(), nullable=True))
        batch.create_foreign_key(
            "fk_voucher_line_source_invoice_company", "invoice_line_items",
            ["company_id", "source_invoice_line_id"], ["company_id", "id"], ondelete="NO ACTION",
        )

    op.create_index(
        "uq_vouchers_company_invoice", "vouchers", ["company_id", "invoice_id"], unique=True,
        sqlite_where=sa.text("invoice_id IS NOT NULL"),
        postgresql_where=sa.text("invoice_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_vouchers_company_invoice", table_name="vouchers")
    with op.batch_alter_table("voucher_lines") as batch:
        batch.drop_constraint("fk_voucher_line_source_invoice_company", type_="foreignkey")
        batch.drop_column("classification_reason")
        batch.drop_column("source_evidence_json")
        batch.drop_column("source_invoice_line_id")
    with op.batch_alter_table("vouchers") as batch:
        batch.drop_constraint("ck_vouchers_vendor_confidence", type_="check")
        batch.drop_constraint("ck_vouchers_gst_treatment", type_="check")
        batch.drop_constraint("fk_vouchers_vendor_company", type_="foreignkey")
        batch.drop_column("gst_treatment")
        batch.drop_column("vendor_match_confidence")
        batch.drop_column("vendor_id")
