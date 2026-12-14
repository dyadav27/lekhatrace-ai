"""Add private GSTR-2B import previews and explicit reconciliation/ITC review."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0011_gstr2b_import_and_itc_review"
down_revision: Union[str, None] = "0010_financial_intelligence"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "gstr2b_import_batches",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("return_period", sa.String(6), nullable=False),
        sa.Column("original_filename", sa.String(255), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("imported_by_user_id", sa.String(36), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="PREVIEW"),
        sa.Column("rows_json", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["company_id", "imported_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_gstr2b_import_actor_company", ondelete="NO ACTION"),
        sa.UniqueConstraint("company_id", "id", name="uq_gstr2b_import_batches_company_id_id"),
        sa.UniqueConstraint("company_id", "content_sha256", name="uq_gstr2b_import_company_hash"),
        sa.CheckConstraint("status IN ('PREVIEW','CONFIRMED','FAILED')", name="ck_gstr2b_import_status"),
    )
    op.create_index("ix_gstr2b_import_batches_company_id", "gstr2b_import_batches", ["company_id"])
    op.create_index("ix_gstr2b_import_batches_return_period", "gstr2b_import_batches", ["return_period"])

    with op.batch_alter_table("gstr2b_records") as batch:
        batch.add_column(sa.Column("import_batch_id", sa.String(36), nullable=True))
        batch.add_column(sa.Column("cess_amount", sa.BigInteger(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("source_values", sa.JSON(), nullable=False, server_default="{}"))
        batch.create_foreign_key("fk_gstr2b_record_import_batch_company", "gstr2b_import_batches",
            ["company_id", "import_batch_id"], ["company_id", "id"], ondelete="NO ACTION")
        batch.create_index("ix_gstr2b_records_import_batch_id", ["import_batch_id"])
        batch.drop_constraint("ck_gstr2b_tax_total", type_="check")
        batch.create_check_constraint("ck_gstr2b_tax_total",
            "ROUND(total_tax * 100) = ROUND(cgst_amount * 100) + ROUND(sgst_amount * 100) + ROUND(igst_amount * 100) + ROUND(cess_amount * 100)")

    with op.batch_alter_table("gst_reconciliations") as batch:
        batch.alter_column("invoice_id", existing_type=sa.String(36), nullable=True)
        batch.add_column(sa.Column("return_period", sa.String(6), nullable=False, server_default="000000"))
        batch.add_column(sa.Column("reconciliation_key", sa.String(80), nullable=True))
        batch.add_column(sa.Column("match_method", sa.String(32), nullable=False, server_default="LEGACY"))
        batch.add_column(sa.Column("comparison_json", sa.JSON(), nullable=False, server_default="{}"))
        batch.add_column(sa.Column("decision_status", sa.String(24), nullable=False, server_default="PENDING"))
        batch.add_column(sa.Column("decision_reason", sa.String(1000), nullable=True))
        batch.add_column(sa.Column("itc_decision_source", sa.String(24), nullable=False, server_default="LEGACY_UNVERIFIED"))
        batch.add_column(sa.Column("eligible_itc_amount", sa.BigInteger(), nullable=True))
        batch.add_column(sa.Column("itc_decision_reason", sa.String(1000), nullable=True))
        batch.create_check_constraint("ck_gst_recon_itc_nonnegative", "eligible_itc_amount IS NULL OR eligible_itc_amount >= 0")
    op.execute("UPDATE gst_reconciliations SET reconciliation_key = 'LEGACY:' || id WHERE reconciliation_key IS NULL")
    with op.batch_alter_table("gst_reconciliations") as batch:
        batch.alter_column("reconciliation_key", existing_type=sa.String(80), nullable=False)
        batch.create_unique_constraint("uq_gst_recon_company_key", ["company_id", "reconciliation_key"])
        batch.create_index("ix_gst_reconciliations_return_period", ["return_period"])


def downgrade() -> None:
    connection = op.get_bind()
    blockers = {
        "import batches": connection.execute(sa.text("SELECT COUNT(*) FROM gstr2b_import_batches")).scalar_one(),
        "imported GSTR-2B rows": connection.execute(sa.text(
            "SELECT COUNT(*) FROM gstr2b_records WHERE import_batch_id IS NOT NULL OR cess_amount != 0")).scalar_one(),
        "missing-book reconciliation rows": connection.execute(sa.text(
            "SELECT COUNT(*) FROM gst_reconciliations WHERE invoice_id IS NULL")).scalar_one(),
        "human decisions": connection.execute(sa.text(
            "SELECT COUNT(*) FROM gst_reconciliations WHERE itc_decision_source = 'HUMAN' "
            "OR decision_status != 'PENDING'")).scalar_one(),
    }
    if any(blockers.values()):
        raise RuntimeError("Refusing destructive GST reporting downgrade; preserve new data before reverting: "
            + ", ".join(f"{name}={count}" for name, count in blockers.items() if count))
    with op.batch_alter_table("gst_reconciliations") as batch:
        batch.drop_index("ix_gst_reconciliations_return_period")
        batch.drop_constraint("uq_gst_recon_company_key", type_="unique")
        batch.drop_constraint("ck_gst_recon_itc_nonnegative", type_="check")
        for column in ("itc_decision_reason", "eligible_itc_amount", "itc_decision_source", "decision_reason",
                       "decision_status", "comparison_json", "match_method", "reconciliation_key", "return_period"):
            batch.drop_column(column)
        batch.alter_column("invoice_id", existing_type=sa.String(36), nullable=False)
    with op.batch_alter_table("gstr2b_records") as batch:
        batch.drop_index("ix_gstr2b_records_import_batch_id")
        batch.drop_constraint("fk_gstr2b_record_import_batch_company", type_="foreignkey")
        batch.drop_constraint("ck_gstr2b_tax_total", type_="check")
        batch.drop_column("source_values")
        batch.drop_column("cess_amount")
        batch.drop_column("import_batch_id")
        batch.create_check_constraint("ck_gstr2b_tax_total",
            "ROUND(total_tax * 100) = ROUND(cgst_amount * 100) + ROUND(sgst_amount * 100) + ROUND(igst_amount * 100)")
    op.drop_index("ix_gstr2b_import_batches_return_period", table_name="gstr2b_import_batches")
    op.drop_index("ix_gstr2b_import_batches_company_id", table_name="gstr2b_import_batches")
    op.drop_table("gstr2b_import_batches")
