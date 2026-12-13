"""Append-only AuditLog model with strict immutability guards."""

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, ForeignKeyConstraint, String, event
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, JSONType
from app.core.exceptions import ImmutabilityError
from app.models.base import TenantMixin, new_uuid, utcnow


class AuditLog(TenantMixin, Base):
    """Append-only forensic audit trail of all user, AI agent, and system actions."""

    __tablename__ = "audit_logs"
    __table_args__ = TenantMixin.tenant_table_args(
        "audit_logs",
        ForeignKeyConstraint(["company_id", "invoice_id"], ["invoices.company_id", "invoices.id"], name="fk_audit_invoice_company", ondelete="NO ACTION"),
        ForeignKeyConstraint(["company_id", "actor_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_audit_actor_membership", ondelete="NO ACTION"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    actor_user_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False, default="USER")
    action: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    invoice_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("invoices.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    summary: Mapped[str] = mapped_column(String(500), nullable=False)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


def _block_audit_log_mutation(_mapper: Any, _connection: Any, _target: Any) -> None:
    """Enforce strict append-only immutability on forensic audit logs."""
    raise ImmutabilityError("Audit logs are append-only and cannot be modified or deleted.")


event.listen(AuditLog, "before_update", _block_audit_log_mutation)
event.listen(AuditLog, "before_delete", _block_audit_log_mutation)
