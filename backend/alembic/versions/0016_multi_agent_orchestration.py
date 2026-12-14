"""Persist bounded accounting-agent tasks, attempts, and validated artifacts."""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0016_multi_agent_orchestration"
down_revision: Union[str, None] = "0015_gst_return_preparation"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tenant_constraints(table: str):
    return [sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
            sa.UniqueConstraint("company_id", "id", name=f"uq_{table}_company_id_id")]


def upgrade() -> None:
    op.create_table("agent_tasks",
        sa.Column("id", sa.String(36), primary_key=True), sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("workflow_id", sa.String(36), nullable=False), sa.Column("task_key", sa.String(80), nullable=False),
        sa.Column("task_type", sa.String(64), nullable=False), sa.Column("agent_name", sa.String(80), nullable=False),
        sa.Column("agent_version", sa.String(32), nullable=False), sa.Column("status", sa.String(24), nullable=False),
        sa.Column("dependencies_json", sa.JSON(), nullable=False), sa.Column("input_reference_json", sa.JSON(), nullable=False),
        sa.Column("idempotency_key", sa.String(180), nullable=False), sa.Column("requested_by_user_id", sa.String(36), nullable=False),
        sa.Column("provider_name", sa.String(64)), sa.Column("model_name", sa.String(100)),
        sa.Column("retry_count", sa.Integer(), nullable=False), sa.Column("max_retries", sa.Integer(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False), sa.Column("error_category", sa.String(64)),
        sa.Column("safe_error_message", sa.Text()), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)), sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False), *_tenant_constraints("agent_tasks"),
        sa.ForeignKeyConstraint(["company_id", "workflow_id"], ["accounting_workflows.company_id", "accounting_workflows.id"], name="fk_agent_tasks_workflow_company"),
        sa.ForeignKeyConstraint(["company_id", "requested_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_agent_task_requester_company"),
        sa.UniqueConstraint("company_id", "workflow_id", "task_key", name="uq_agent_task_workflow_key"),
        sa.UniqueConstraint("company_id", "idempotency_key", name="uq_agent_task_idempotency"),
        sa.UniqueConstraint("company_id", "workflow_id", "id", name="uq_agent_task_workflow_id"),
        sa.CheckConstraint("status IN ('PENDING','RUNNING','COMPLETED','FAILED','RETRY_PENDING','BLOCKED','CANCELLED','REVIEW_REQUIRED')", name="ck_agent_task_status"),
        sa.CheckConstraint("retry_count >= 0 AND max_retries >= 0 AND timeout_seconds > 0", name="ck_agent_task_retry_timeout"))
    op.create_index("ix_agent_tasks_company_id", "agent_tasks", ["company_id"])
    op.create_index("ix_agent_tasks_workflow_id", "agent_tasks", ["workflow_id"])
    op.create_index("ix_agent_tasks_status", "agent_tasks", ["status"])
    op.create_table("agent_task_attempts",
        sa.Column("id", sa.String(36), primary_key=True), sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("workflow_id", sa.String(36), nullable=False), sa.Column("task_id", sa.String(36), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False), sa.Column("agent_name", sa.String(80), nullable=False),
        sa.Column("agent_version", sa.String(32), nullable=False), sa.Column("status", sa.String(24), nullable=False),
        sa.Column("provider_name", sa.String(64)), sa.Column("model_name", sa.String(100)),
        sa.Column("input_reference_json", sa.JSON(), nullable=False), sa.Column("artifact_id", sa.String(36)),
        sa.Column("error_category", sa.String(64)), sa.Column("safe_error_message", sa.Text()),
        sa.Column("duration_ms", sa.Integer()), sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)), *_tenant_constraints("agent_task_attempts"),
        sa.ForeignKeyConstraint(["company_id", "workflow_id", "task_id"], ["agent_tasks.company_id", "agent_tasks.workflow_id", "agent_tasks.id"], name="fk_agent_attempt_task_company", ondelete="CASCADE"),
        sa.UniqueConstraint("company_id", "task_id", "attempt_number", name="uq_agent_attempt_number"),
        sa.CheckConstraint("status IN ('RUNNING','COMPLETED','FAILED','RETRY_PENDING','BLOCKED','CANCELLED','REVIEW_REQUIRED')", name="ck_agent_attempt_status"),
        sa.CheckConstraint("attempt_number > 0 AND (duration_ms IS NULL OR duration_ms >= 0)", name="ck_agent_attempt_duration"))
    op.create_index("ix_agent_task_attempts_company_id", "agent_task_attempts", ["company_id"])
    op.create_index("ix_agent_task_attempts_workflow_id", "agent_task_attempts", ["workflow_id"])
    op.create_index("ix_agent_task_attempts_task_id", "agent_task_attempts", ["task_id"])
    op.create_table("workflow_artifacts",
        sa.Column("id", sa.String(36), primary_key=True), sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("workflow_id", sa.String(36), nullable=False), sa.Column("task_id", sa.String(36), nullable=False),
        sa.Column("artifact_type", sa.String(64), nullable=False), sa.Column("source_agent", sa.String(80), nullable=False),
        sa.Column("agent_version", sa.String(32), nullable=False), sa.Column("provider_name", sa.String(64)),
        sa.Column("model_name", sa.String(100)), sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("source_references_json", sa.JSON(), nullable=False), sa.Column("evidence_references_json", sa.JSON(), nullable=False),
        sa.Column("confidence_dimensions_json", sa.JSON(), nullable=False), sa.Column("validation_status", sa.String(24), nullable=False),
        sa.Column("human_review_status", sa.String(24), nullable=False), sa.Column("created_by_user_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False), sa.Column("artifact_hash", sa.String(64), nullable=False),
        *_tenant_constraints("workflow_artifacts"),
        sa.ForeignKeyConstraint(["company_id", "workflow_id", "task_id"], ["agent_tasks.company_id", "agent_tasks.workflow_id", "agent_tasks.id"], name="fk_workflow_artifact_task_company", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id", "created_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_workflow_artifact_creator_company"),
        sa.CheckConstraint("validation_status IN ('VALIDATED','REVIEW_REQUIRED','REJECTED')", name="ck_workflow_artifact_validation"),
        sa.CheckConstraint("human_review_status IN ('NOT_REQUIRED','PENDING','ACKNOWLEDGED','REJECTED')", name="ck_workflow_artifact_human_review"))
    op.create_index("ix_workflow_artifacts_company_id", "workflow_artifacts", ["company_id"])
    op.create_index("ix_workflow_artifacts_workflow_id", "workflow_artifacts", ["workflow_id"])
    op.create_index("ix_workflow_artifacts_task_id", "workflow_artifacts", ["task_id"])


def downgrade() -> None:
    op.drop_table("workflow_artifacts")
    op.drop_table("agent_task_attempts")
    op.drop_table("agent_tasks")
