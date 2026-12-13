"""Persist upload operations for crash recovery."""

from alembic import op
import sqlalchemy as sa

revision = "0004_upload_lifecycle"
down_revision = "0003_integer_paise"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "upload_operations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("uploaded_by_user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("staging_name", sa.String(100), nullable=False),
        sa.Column("storage_key", sa.String(500), nullable=False),
        sa.Column("sha256_hash", sa.String(64), nullable=False),
        sa.Column("file_size_bytes", sa.Integer(), nullable=False),
        sa.Column("original_filename", sa.String(255), nullable=False),
        sa.Column("mime_type", sa.String(100), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("company_id", "id", name="uq_upload_operations_company_id_id"),
        sa.CheckConstraint("status IN ('STAGING','PUBLISHING','UPLOADED','FAILED')", name="ck_upload_operations_status"),
        sa.CheckConstraint("file_size_bytes > 0", name="ck_upload_operations_positive_size"),
        sa.ForeignKeyConstraint(
            ["company_id", "uploaded_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_upload_operations_uploader_membership",
            ondelete="NO ACTION",
        ),
    )
    op.create_index("ix_upload_operations_company_id", "upload_operations", ["company_id"])
    with op.batch_alter_table("documents") as batch_op:
        batch_op.add_column(sa.Column("upload_operation_id", sa.String(36), nullable=True))
        batch_op.create_unique_constraint("uq_documents_upload_operation_id", ["upload_operation_id"])
        batch_op.create_foreign_key(
            "fk_documents_upload_operation_tenant", "upload_operations",
            ["company_id", "upload_operation_id"], ["company_id", "id"],
            ondelete="RESTRICT",
        )


def downgrade() -> None:
    with op.batch_alter_table("documents") as batch_op:
        batch_op.drop_constraint("fk_documents_upload_operation_tenant", type_="foreignkey")
        batch_op.drop_constraint("uq_documents_upload_operation_id", type_="unique")
        batch_op.drop_column("upload_operation_id")
    op.drop_index("ix_upload_operations_company_id", table_name="upload_operations")
    op.drop_table("upload_operations")
