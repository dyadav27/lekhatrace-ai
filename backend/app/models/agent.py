"""AgentRun and AgentEvent telemetry models for multi-agent workflow observability."""

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, JSONType
from app.models.base import TenantMixin, new_uuid, utcnow


class AgentRun(TenantMixin, Base):
    """Execution record for a multi-agent invoice processing workflow run."""

    __tablename__ = "agent_runs"
    __table_args__ = TenantMixin.tenant_table_args(
        "agent_runs",
        TenantMixin.tenant_fk("invoice_id", "invoices", ondelete="CASCADE", name="fk_agent_runs_invoice_company"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    invoice_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("invoices.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    workflow_run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    workflow_name: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="RUNNING")
    provider_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    events: Mapped[list["AgentEvent"]] = relationship(
        back_populates="agent_run",
        cascade="all, delete-orphan",
        foreign_keys="AgentEvent.agent_run_id",
    )


class AgentEvent(TenantMixin, Base):
    """Individual agent stage telemetry event within an AgentRun."""

    __tablename__ = "agent_events"
    __table_args__ = TenantMixin.tenant_table_args(
        "agent_events",
        TenantMixin.tenant_fk("agent_run_id", "agent_runs", ondelete="CASCADE", name="fk_agent_events_run_company"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    agent_run_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("agent_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    agent_name: Mapped[str] = mapped_column(String(100), nullable=False)
    workflow_stage: Mapped[str] = mapped_column(String(100), nullable=False)
    input_references: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    structured_output: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    execution_status: Mapped[str] = mapped_column(String(32), nullable=False)
    validation_result: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    error_details: Mapped[str | None] = mapped_column(Text, nullable=True)
    execution_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    agent_run: Mapped["AgentRun"] = relationship(back_populates="events", foreign_keys=[agent_run_id])
