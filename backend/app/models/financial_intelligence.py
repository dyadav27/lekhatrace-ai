"""Deterministic financial intelligence scans and human investigations."""

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, JSON, String, Text, UniqueConstraint, event
from sqlalchemy.orm import Mapped, Mapper, mapped_column

from app.core.database import Base
from app.models.base import TenantMixin, new_uuid, utcnow
from app.core.exceptions import ImmutabilityError


class FinancialIntelligenceScan(TenantMixin, Base):
    __tablename__ = "financial_intelligence_scans"
    __table_args__ = TenantMixin.tenant_table_args(
        __tablename__,
        ForeignKeyConstraint(["company_id", "started_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_fi_scan_starter_membership", ondelete="NO ACTION"),
        CheckConstraint("status IN ('RUNNING','COMPLETED','PARTIAL','FAILED')", name="ck_fi_scan_status"),
        Index("ix_fi_scans_company_started", "company_id", "started_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    started_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="RUNNING")
    rules_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    counts_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    errors_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    records_inspected: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExceptionFinding(TenantMixin, Base):
    __tablename__ = "exception_findings"
    __table_args__ = TenantMixin.tenant_table_args(
        __tablename__,
        UniqueConstraint("company_id", "fingerprint", name="uq_exception_finding_fingerprint"),
        ForeignKeyConstraint(["company_id", "latest_scan_id"], ["financial_intelligence_scans.company_id", "financial_intelligence_scans.id"], name="fk_exception_latest_scan_company", ondelete="NO ACTION"),
        ForeignKeyConstraint(["company_id", "assigned_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_exception_assignee_membership", ondelete="NO ACTION"),
        Index("ix_exception_company_status_severity", "company_id", "status", "severity"),
        Index("ix_exception_company_type_seen", "company_id", "exception_type", "last_seen_at"),
        CheckConstraint("status IN ('OPEN','INVESTIGATING','RESOLVED','DISMISSED')", name="ck_exception_finding_status"),
        CheckConstraint("severity IN ('INFORMATIONAL','LOW','MEDIUM','HIGH','CRITICAL')", name="ck_exception_finding_severity"),
        CheckConstraint("explanation_source IN ('DETERMINISTIC','AI')", name="ck_exception_finding_explanation_source"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    latest_scan_id: Mapped[str | None] = mapped_column(String(36))
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    rule_id: Mapped[str] = mapped_column(String(100), nullable=False)
    rule_version: Mapped[str] = mapped_column(String(32), nullable=False)
    exception_type: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="OPEN")
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    explanation_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    explanation_source: Mapped[str] = mapped_column(String(24), nullable=False, default="DETERMINISTIC")
    related_records_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    relevant_data_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    assigned_user_id: Mapped[str | None] = mapped_column(String(36))
    occurrence_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExceptionFindingEvidence(TenantMixin, Base):
    """Evidence pointers deliberately avoid source FKs so findings survive source deletion."""
    __tablename__ = "exception_finding_evidence"
    __table_args__ = TenantMixin.tenant_table_args(
        __tablename__,
        UniqueConstraint("company_id", "finding_id", "source_type", "source_id", "field_name", name="uq_exception_evidence_source"),
        TenantMixin.tenant_fk("finding_id", "exception_findings", ondelete="CASCADE", name="fk_exception_evidence_finding_company"),
        Index("ix_exception_evidence_company_finding", "company_id", "finding_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    finding_id: Mapped[str] = mapped_column(String(36), nullable=False)
    source_type: Mapped[str] = mapped_column(String(64), nullable=False)
    source_id: Mapped[str] = mapped_column(String(36), nullable=False)
    field_name: Mapped[str | None] = mapped_column(String(100))
    snapshot_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class ExceptionFindingHistory(TenantMixin, Base):
    __tablename__ = "exception_finding_history"
    __table_args__ = TenantMixin.tenant_table_args(
        __tablename__,
        TenantMixin.tenant_fk("finding_id", "exception_findings", ondelete="CASCADE", name="fk_exception_history_finding_company"),
        ForeignKeyConstraint(["company_id", "actor_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_exception_history_actor_membership", ondelete="NO ACTION"),
        Index("ix_exception_history_company_finding", "company_id", "finding_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    finding_id: Mapped[str] = mapped_column(String(36), nullable=False)
    actor_user_id: Mapped[str | None] = mapped_column(String(36))
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False, default="USER")
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    previous_status: Mapped[str | None] = mapped_column(String(20))
    new_status: Mapped[str | None] = mapped_column(String(20))
    explanation: Mapped[str | None] = mapped_column(Text)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


def _block_history_mutation(_mapper: Mapper, _connection: Any, _target: ExceptionFindingHistory) -> None:
    raise ImmutabilityError("Financial finding history is append-only and cannot be modified or deleted.")


event.listen(ExceptionFindingHistory, "before_update", _block_history_mutation)
event.listen(ExceptionFindingHistory, "before_delete", _block_history_mutation)
