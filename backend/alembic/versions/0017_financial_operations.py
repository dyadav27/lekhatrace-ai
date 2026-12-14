"""Durable financial operations events, work queue, notifications, worker history."""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0017_financial_operations"
down_revision: Union[str, None] = "0016_multi_agent_orchestration"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tenant(table: str):
    return [sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
            sa.UniqueConstraint("company_id", "id", name=f"uq_{table}_company_id_id")]


def upgrade() -> None:
    op.create_table("operational_events",
        sa.Column("id", sa.String(36), primary_key=True), sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False), sa.Column("source_module", sa.String(64), nullable=False),
        sa.Column("source_record_id", sa.String(36), nullable=False), sa.Column("idempotency_key", sa.String(180), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False), sa.Column("safe_metadata_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False), sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False), sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_owner", sa.String(100)), sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("last_error_category", sa.String(64)), sa.Column("safe_last_error", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False), sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)), *_tenant("operational_events"),
        sa.UniqueConstraint("company_id", "idempotency_key", name="uq_ops_event_idempotency"),
        sa.CheckConstraint("status IN ('PENDING','PROCESSING','RETRY_PENDING','COMPLETED','DEAD')", name="ck_ops_event_status"),
        sa.CheckConstraint("attempt_count >= 0 AND max_attempts > 0", name="ck_ops_event_attempts"))
    op.create_index("ix_operational_events_company_id", "operational_events", ["company_id"])
    op.create_index("ix_operational_events_status", "operational_events", ["status"])
    op.create_index("ix_ops_event_claim", "operational_events", ["status", "available_at", "lease_expires_at"])

    op.create_table("operational_work_items",
        sa.Column("id", sa.String(36), primary_key=True), sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("work_type", sa.String(48), nullable=False), sa.Column("title", sa.String(240), nullable=False),
        sa.Column("explanation", sa.String(1000), nullable=False), sa.Column("source_references_json", sa.JSON(), nullable=False),
        sa.Column("workflow_id", sa.String(36)), sa.Column("source_fingerprint", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(180), nullable=False), sa.Column("priority", sa.String(16), nullable=False),
        sa.Column("priority_is_manual", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("priority_reason", sa.String(500), nullable=False), sa.Column("status", sa.String(24), nullable=False),
        sa.Column("assigned_user_id", sa.String(36)), sa.Column("due_at", sa.DateTime(timezone=True)),
        sa.Column("resolution_details", sa.String(1000)), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False), *_tenant("operational_work_items"),
        sa.ForeignKeyConstraint(["company_id", "workflow_id"], ["accounting_workflows.company_id", "accounting_workflows.id"], name="fk_ops_workflow_company"),
        sa.ForeignKeyConstraint(["company_id", "assigned_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_ops_work_assignee_company"),
        sa.UniqueConstraint("company_id", "idempotency_key", name="uq_ops_work_idempotency"),
        sa.CheckConstraint("status IN ('OPEN','IN_PROGRESS','WAITING_FOR_REVIEW','BLOCKED','RESOLVED','DISMISSED')", name="ck_ops_work_status"),
        sa.CheckConstraint("priority IN ('CRITICAL','HIGH','MEDIUM','LOW')", name="ck_ops_work_priority"))
    op.create_index("ix_operational_work_items_company_id", "operational_work_items", ["company_id"])
    op.create_index("ix_operational_work_items_status", "operational_work_items", ["status"])
    op.create_index("ix_ops_work_queue", "operational_work_items", ["company_id", "status", "priority", "updated_at"])

    op.create_table("operational_work_item_history",
        sa.Column("id", sa.String(36), primary_key=True), sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("work_item_id", sa.String(36), nullable=False), sa.Column("actor_user_id", sa.String(36)),
        sa.Column("action", sa.String(32), nullable=False), sa.Column("details_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False), *_tenant("operational_work_item_history"),
        sa.ForeignKeyConstraint(["company_id", "work_item_id"], ["operational_work_items.company_id", "operational_work_items.id"], name="fk_ops_work_history_item_company", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id", "actor_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_ops_work_history_actor_company"))
    op.create_index("ix_operational_work_item_history_company_id", "operational_work_item_history", ["company_id"])
    op.create_index("ix_operational_work_item_history_work_item_id", "operational_work_item_history", ["work_item_id"])

    op.create_table("operational_notifications",
        sa.Column("id", sa.String(36), primary_key=True), sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("user_id", sa.String(36)), sa.Column("work_item_id", sa.String(36)),
        sa.Column("notification_type", sa.String(48), nullable=False), sa.Column("title", sa.String(240), nullable=False),
        sa.Column("idempotency_key", sa.String(180), nullable=False), sa.Column("navigation_path", sa.String(240), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False), sa.Column("read_at", sa.DateTime(timezone=True)),
        *_tenant("operational_notifications"),
        sa.ForeignKeyConstraint(["company_id", "user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_ops_notification_user_company"),
        sa.ForeignKeyConstraint(["company_id", "work_item_id"], ["operational_work_items.company_id", "operational_work_items.id"], name="fk_ops_notification_item_company"),
        sa.UniqueConstraint("company_id", "idempotency_key", name="uq_ops_notification_idempotency"))
    op.create_index("ix_operational_notifications_company_id", "operational_notifications", ["company_id"])
    op.create_index("ix_ops_notification_user_unread", "operational_notifications", ["company_id", "user_id", "read_at"])

    op.create_table("operational_worker_runs",
        sa.Column("id", sa.String(36), primary_key=True), sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("worker_id", sa.String(100), nullable=False), sa.Column("status", sa.String(16), nullable=False),
        sa.Column("events_claimed", sa.Integer(), nullable=False), sa.Column("work_items_refreshed", sa.Integer(), nullable=False),
        sa.Column("safe_error", sa.String(500)), sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)), *_tenant("operational_worker_runs"),
        sa.CheckConstraint("status IN ('RUNNING','COMPLETED','PARTIAL','FAILED')", name="ck_ops_worker_status"))
    op.create_index("ix_operational_worker_runs_company_id", "operational_worker_runs", ["company_id"])
    op.create_index("ix_ops_worker_company_started", "operational_worker_runs", ["company_id", "started_at"])


def downgrade() -> None:
    op.drop_table("operational_worker_runs")
    op.drop_table("operational_notifications")
    op.drop_table("operational_work_item_history")
    op.drop_table("operational_work_items")
    op.drop_table("operational_events")
