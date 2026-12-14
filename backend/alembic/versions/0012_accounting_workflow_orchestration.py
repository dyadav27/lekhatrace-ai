"""Add durable invoice accounting workflow executions and step history."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0012_accounting_workflow_orchestration"
down_revision: Union[str, None] = "0011_gstr2b_import_and_itc_review"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "accounting_workflows",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("document_id", sa.String(36), sa.ForeignKey("documents.id"), nullable=False),
        sa.Column("invoice_id", sa.String(36), sa.ForeignKey("invoices.id"), nullable=True),
        sa.Column("initiated_by_user_id", sa.String(36), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="QUEUED"),
        sa.Column("current_step", sa.String(64), nullable=False, server_default="DOCUMENT_READINESS"),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("workflow_version", sa.String(24), nullable=False, server_default="1"),
        sa.Column("correlation_id", sa.String(36), nullable=False),
        sa.Column("error_category", sa.String(64), nullable=True),
        sa.Column("safe_error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("company_id", "id", name="uq_accounting_workflows_company_id_id"),
        sa.UniqueConstraint("company_id", "document_id", name="uq_accounting_workflow_document"),
        sa.UniqueConstraint("correlation_id", name="uq_accounting_workflows_correlation_id"),
        sa.ForeignKeyConstraint(["company_id", "document_id"], ["documents.company_id", "documents.id"], name="fk_accounting_workflows_document_company"),
        sa.ForeignKeyConstraint(["company_id", "invoice_id"], ["invoices.company_id", "invoices.id"], name="fk_accounting_workflows_invoice_company"),
        sa.ForeignKeyConstraint(["company_id", "initiated_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_accounting_workflows_actor_company"),
        sa.CheckConstraint("status IN ('QUEUED','PROCESSING','NEEDS_REVIEW','READY_FOR_VOUCHER','VOUCHER_DRAFTED','APPROVED','COMPLETED','FAILED','CANCELLED')", name="ck_accounting_workflow_status"),
    )
    op.create_index("ix_accounting_workflows_company_id", "accounting_workflows", ["company_id"])
    op.create_index("ix_accounting_workflows_document_id", "accounting_workflows", ["document_id"])
    op.create_index("ix_accounting_workflows_invoice_id", "accounting_workflows", ["invoice_id"])
    op.create_index("ix_accounting_workflows_status", "accounting_workflows", ["status"])

    op.create_table(
        "accounting_workflow_steps",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workflow_id", sa.String(36), sa.ForeignKey("accounting_workflows.id", ondelete="CASCADE"), nullable=False),
        sa.Column("step_key", sa.String(64), nullable=False),
        sa.Column("step_name", sa.String(120), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("input_references", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("output_references", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("explanation", sa.Text(), nullable=True),
        sa.Column("error_category", sa.String(64), nullable=True),
        sa.Column("safe_error_message", sa.Text(), nullable=True),
        sa.Column("requires_human", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("company_id", "id", name="uq_accounting_workflow_steps_company_id_id"),
        sa.UniqueConstraint("company_id", "workflow_id", "step_key", "attempt_number", name="uq_accounting_workflow_step_attempt"),
        sa.ForeignKeyConstraint(["company_id", "workflow_id"], ["accounting_workflows.company_id", "accounting_workflows.id"], name="fk_accounting_workflow_steps_workflow_company", ondelete="CASCADE"),
        sa.CheckConstraint("status IN ('STARTED','COMPLETED','FAILED','NEEDS_REVIEW','SKIPPED')", name="ck_accounting_workflow_step_status"),
    )
    op.create_index("ix_accounting_workflow_steps_company_id", "accounting_workflow_steps", ["company_id"])
    op.create_index("ix_accounting_workflow_steps_workflow_id", "accounting_workflow_steps", ["workflow_id"])


def downgrade() -> None:
    op.drop_index("ix_accounting_workflow_steps_workflow_id", table_name="accounting_workflow_steps")
    op.drop_index("ix_accounting_workflow_steps_company_id", table_name="accounting_workflow_steps")
    op.drop_table("accounting_workflow_steps")
    op.drop_index("ix_accounting_workflows_status", table_name="accounting_workflows")
    op.drop_index("ix_accounting_workflows_invoice_id", table_name="accounting_workflows")
    op.drop_index("ix_accounting_workflows_document_id", table_name="accounting_workflows")
    op.drop_index("ix_accounting_workflows_company_id", table_name="accounting_workflows")
    op.drop_table("accounting_workflows")
