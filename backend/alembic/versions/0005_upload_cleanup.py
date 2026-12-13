"""Persist verified upload cleanup state and uniqueness guards."""

from alembic import op
import sqlalchemy as sa

revision = "0005_upload_cleanup"
down_revision = "0004_upload_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("upload_operations") as batch_op:
        batch_op.drop_constraint("ck_upload_operations_status", type_="check")
        batch_op.create_check_constraint(
            "ck_upload_operations_status",
            "status IN ('STAGING','PUBLISHING','UPLOADED','FAILED','CLEANED')",
        )
        batch_op.create_unique_constraint(
            "uq_upload_operations_company_storage_key", ["company_id", "storage_key"]
        )
        batch_op.create_unique_constraint(
            "uq_upload_operations_company_staging_name", ["company_id", "staging_name"]
        )
    op.create_index(
        "ix_upload_operations_company_hash_status",
        "upload_operations",
        ["company_id", "sha256_hash", "status"],
    )


def downgrade() -> None:
    op.drop_index("ix_upload_operations_company_hash_status", table_name="upload_operations")
    with op.batch_alter_table("upload_operations") as batch_op:
        batch_op.drop_constraint("uq_upload_operations_company_staging_name", type_="unique")
        batch_op.drop_constraint("uq_upload_operations_company_storage_key", type_="unique")
        batch_op.drop_constraint("ck_upload_operations_status", type_="check")
        batch_op.create_check_constraint(
            "ck_upload_operations_status", "status IN ('STAGING','PUBLISHING','UPLOADED','FAILED')"
        )
