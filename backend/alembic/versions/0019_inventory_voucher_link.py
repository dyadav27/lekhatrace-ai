"""Link inventory accounting proposals to the existing voucher workflow.

Revision ID: 0019_inventory_voucher_link
Revises: 0018_inventory_accounting
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0019_inventory_voucher_link"
down_revision: Union[str, None] = "0018_inventory_accounting"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("inventory_adjustment_requests") as batch:
        batch.add_column(sa.Column("supporting_note", sa.Text(), nullable=True))
    with op.batch_alter_table("inventory_accounting_proposals") as batch:
        batch.add_column(sa.Column("voucher_id", sa.String(36), nullable=True))
        batch.drop_constraint("ck_inventory_proposal_status", type_="check")
        batch.create_check_constraint("ck_inventory_proposal_status",
            "status IN ('REVIEW_REQUIRED','REJECTED','LINKED_TO_EXISTING_VOUCHER','VOUCHER_PROPOSED','VOUCHER_APPROVED')")
        batch.create_foreign_key("fk_inventory_proposal_voucher_company", "vouchers",
            ["company_id", "voucher_id"], ["company_id", "id"])
        batch.create_unique_constraint("uq_inventory_proposal_voucher", ["company_id", "voucher_id"])


def downgrade() -> None:
    with op.batch_alter_table("inventory_accounting_proposals") as batch:
        batch.drop_constraint("uq_inventory_proposal_voucher", type_="unique")
        batch.drop_constraint("fk_inventory_proposal_voucher_company", type_="foreignkey")
        batch.drop_constraint("ck_inventory_proposal_status", type_="check")
        batch.create_check_constraint("ck_inventory_proposal_status",
            "status IN ('REVIEW_REQUIRED','REJECTED','LINKED_TO_EXISTING_VOUCHER')")
        batch.drop_column("voucher_id")
    with op.batch_alter_table("inventory_adjustment_requests") as batch:
        batch.drop_column("supporting_note")
