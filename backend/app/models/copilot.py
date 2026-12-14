"""Tenant- and user-scoped persistence for grounded copilot conversations."""

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, JSONType
from app.models.base import TenantMixin, new_uuid, utcnow


class CopilotConversation(TenantMixin, Base):
    __tablename__ = "copilot_conversations"
    __table_args__ = TenantMixin.tenant_table_args(
        __tablename__,
        ForeignKeyConstraint(["company_id", "user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_copilot_conversation_user_company"),
        CheckConstraint("status IN ('ACTIVE','ARCHIVED')", name="ck_copilot_conversation_status"),
        Index("ix_copilot_conversation_user_updated", "company_id", "user_id", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(160), nullable=False, default="New conversation")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
    messages: Mapped[list["CopilotMessage"]] = relationship(back_populates="conversation", cascade="all, delete-orphan", order_by="CopilotMessage.created_at", foreign_keys="CopilotMessage.conversation_id")


class CopilotMessage(TenantMixin, Base):
    __tablename__ = "copilot_messages"
    __table_args__ = TenantMixin.tenant_table_args(
        __tablename__,
        TenantMixin.tenant_fk("conversation_id", "copilot_conversations", ondelete="CASCADE", name="fk_copilot_message_conversation_company"),
        ForeignKeyConstraint(["company_id", "reply_to_message_id"], ["copilot_messages.company_id", "copilot_messages.id"], name="fk_copilot_message_reply_company", ondelete="CASCADE"),
        UniqueConstraint("company_id", "conversation_id", "id", name="uq_copilot_message_conversation_identity"),
        UniqueConstraint("company_id", "conversation_id", "client_message_id", name="uq_copilot_message_idempotency"),
        CheckConstraint("role IN ('USER','ASSISTANT')", name="ck_copilot_message_role"),
        CheckConstraint("length(content) <= 4000", name="ck_copilot_message_content_length"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    conversation_id: Mapped[str] = mapped_column(String(36), ForeignKey("copilot_conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    reply_to_message_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("copilot_messages.id", ondelete="CASCADE"), nullable=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    intent_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    response_metadata: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    client_message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    conversation: Mapped[CopilotConversation] = relationship(back_populates="messages", foreign_keys=[conversation_id])
    tool_executions: Mapped[list["CopilotToolExecution"]] = relationship(back_populates="message", cascade="all, delete-orphan", foreign_keys="CopilotToolExecution.message_id")


class CopilotToolExecution(TenantMixin, Base):
    __tablename__ = "copilot_tool_executions"
    __table_args__ = TenantMixin.tenant_table_args(
        __tablename__,
        TenantMixin.tenant_fk("conversation_id", "copilot_conversations", ondelete="CASCADE", name="fk_copilot_tool_conversation_company"),
        ForeignKeyConstraint(["company_id", "conversation_id", "message_id"], ["copilot_messages.company_id", "copilot_messages.conversation_id", "copilot_messages.id"], name="fk_copilot_tool_message_conversation_company", ondelete="CASCADE"),
        CheckConstraint("execution_status IN ('COMPLETED','FAILED','UNSUPPORTED')", name="ck_copilot_tool_execution_status"),
        Index("ix_copilot_tool_conversation_started", "company_id", "conversation_id", "started_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    conversation_id: Mapped[str] = mapped_column(String(36), ForeignKey("copilot_conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    message_id: Mapped[str] = mapped_column(String(36), ForeignKey("copilot_messages.id", ondelete="CASCADE"), nullable=False, index=True)
    tool_name: Mapped[str] = mapped_column(String(80), nullable=False)
    sanitized_input: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    execution_status: Mapped[str] = mapped_column(String(16), nullable=False)
    sanitized_output_reference: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    message: Mapped[CopilotMessage] = relationship(back_populates="tool_executions", foreign_keys=[message_id])
