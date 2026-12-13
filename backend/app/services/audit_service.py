"""Append-only forensic audit logging service."""

from typing import Any

from sqlalchemy.orm import Session

from app.models.audit import AuditLog


def record_audit_event(
    db: Session,
    *,
    company_id: str,
    actor_user_id: str | None,
    actor_type: str,
    action: str,
    entity_type: str,
    entity_id: str,
    summary: str,
    details_json: dict[str, Any] | None = None,
    invoice_id: str | None = None,
) -> AuditLog:
    """Append an immutable AuditLog entry within the active database transaction."""
    entry = AuditLog(
        company_id=company_id,
        actor_user_id=actor_user_id,
        actor_type=actor_type,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        invoice_id=invoice_id,
        summary=summary,
        details_json=details_json or {},
    )
    db.add(entry)
    db.flush()
    return entry
