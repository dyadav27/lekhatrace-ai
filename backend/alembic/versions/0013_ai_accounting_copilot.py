"""Add company- and user-scoped copilot conversations, messages, and tool records."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0013_ai_accounting_copilot"
down_revision: Union[str, None] = "0012_accounting_workflow_orchestration"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "copilot_conversations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("company_id", "id", name="uq_copilot_conversations_company_id_id"),
        sa.ForeignKeyConstraint(["company_id", "user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_copilot_conversation_user_company"),
        sa.CheckConstraint("status IN ('ACTIVE','ARCHIVED')", name="ck_copilot_conversation_status"),
    )
    op.create_index("ix_copilot_conversations_company_id", "copilot_conversations", ["company_id"])
    op.create_index("ix_copilot_conversations_user_id", "copilot_conversations", ["user_id"])
    op.create_index("ix_copilot_conversation_user_updated", "copilot_conversations", ["company_id", "user_id", "updated_at"])

    op.create_table(
        "copilot_messages",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey("copilot_conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("reply_to_message_id", sa.String(36), sa.ForeignKey("copilot_messages.id", ondelete="CASCADE"), nullable=True),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("intent_json", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("response_metadata", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("client_message_id", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("company_id", "id", name="uq_copilot_messages_company_id_id"),
        sa.UniqueConstraint("company_id", "conversation_id", "id", name="uq_copilot_message_conversation_identity"),
        sa.UniqueConstraint("company_id", "conversation_id", "client_message_id", name="uq_copilot_message_idempotency"),
        sa.ForeignKeyConstraint(["company_id", "conversation_id"], ["copilot_conversations.company_id", "copilot_conversations.id"], name="fk_copilot_message_conversation_company", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id", "reply_to_message_id"], ["copilot_messages.company_id", "copilot_messages.id"], name="fk_copilot_message_reply_company", ondelete="CASCADE"),
        sa.CheckConstraint("role IN ('USER','ASSISTANT')", name="ck_copilot_message_role"),
        sa.CheckConstraint("length(content) <= 4000", name="ck_copilot_message_content_length"),
    )
    op.create_index("ix_copilot_messages_company_id", "copilot_messages", ["company_id"])
    op.create_index("ix_copilot_messages_conversation_id", "copilot_messages", ["conversation_id"])

    op.create_table(
        "copilot_tool_executions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey("copilot_conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("message_id", sa.String(36), sa.ForeignKey("copilot_messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tool_name", sa.String(80), nullable=False),
        sa.Column("sanitized_input", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("execution_status", sa.String(16), nullable=False),
        sa.Column("sanitized_output_reference", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("error_category", sa.String(64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("company_id", "id", name="uq_copilot_tool_executions_company_id_id"),
        sa.ForeignKeyConstraint(["company_id", "conversation_id"], ["copilot_conversations.company_id", "copilot_conversations.id"], name="fk_copilot_tool_conversation_company", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id", "conversation_id", "message_id"], ["copilot_messages.company_id", "copilot_messages.conversation_id", "copilot_messages.id"], name="fk_copilot_tool_message_conversation_company", ondelete="CASCADE"),
        sa.CheckConstraint("execution_status IN ('COMPLETED','FAILED','UNSUPPORTED')", name="ck_copilot_tool_execution_status"),
    )
    op.create_index("ix_copilot_tool_executions_company_id", "copilot_tool_executions", ["company_id"])
    op.create_index("ix_copilot_tool_executions_conversation_id", "copilot_tool_executions", ["conversation_id"])
    op.create_index("ix_copilot_tool_executions_message_id", "copilot_tool_executions", ["message_id"])
    op.create_index("ix_copilot_tool_conversation_started", "copilot_tool_executions", ["company_id", "conversation_id", "started_at"])


def downgrade() -> None:
    op.drop_index("ix_copilot_tool_conversation_started", table_name="copilot_tool_executions")
    op.drop_index("ix_copilot_tool_executions_message_id", table_name="copilot_tool_executions")
    op.drop_index("ix_copilot_tool_executions_conversation_id", table_name="copilot_tool_executions")
    op.drop_index("ix_copilot_tool_executions_company_id", table_name="copilot_tool_executions")
    op.drop_table("copilot_tool_executions")
    op.drop_index("ix_copilot_messages_conversation_id", table_name="copilot_messages")
    op.drop_index("ix_copilot_messages_company_id", table_name="copilot_messages")
    op.drop_table("copilot_messages")
    op.drop_index("ix_copilot_conversation_user_updated", table_name="copilot_conversations")
    op.drop_index("ix_copilot_conversations_user_id", table_name="copilot_conversations")
    op.drop_index("ix_copilot_conversations_company_id", table_name="copilot_conversations")
    op.drop_table("copilot_conversations")
