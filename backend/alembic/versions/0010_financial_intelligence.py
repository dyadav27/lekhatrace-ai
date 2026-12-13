"""Add deterministic financial intelligence scans and investigations.

Revision ID: 0010_financial_intelligence
Revises: 0009_bank_statement_reconciliation
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0010_financial_intelligence"
down_revision: Union[str, None] = "0009_bank_statement_reconciliation"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table("financial_intelligence_scans",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("started_by_user_id", sa.String(36), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("rules_json", sa.JSON(), nullable=False),
        sa.Column("counts_json", sa.JSON(), nullable=False),
        sa.Column("errors_json", sa.JSON(), nullable=False),
        sa.Column("records_inspected", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("status IN ('RUNNING','COMPLETED','PARTIAL','FAILED')", name="ck_fi_scan_status"),
        sa.UniqueConstraint("company_id", "id", name="uq_financial_intelligence_scans_company_id_id"),
        sa.ForeignKeyConstraint(["company_id", "started_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_fi_scan_starter_membership", ondelete="NO ACTION"),
    )
    op.create_index("ix_financial_intelligence_scans_company_id", "financial_intelligence_scans", ["company_id"])
    op.create_index("ix_fi_scans_company_started", "financial_intelligence_scans", ["company_id", "started_at"])

    op.create_table("exception_findings",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("latest_scan_id", sa.String(36)),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("rule_id", sa.String(100), nullable=False),
        sa.Column("rule_version", sa.String(32), nullable=False),
        sa.Column("exception_type", sa.String(64), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("explanation_json", sa.JSON(), nullable=False),
        sa.Column("explanation_source", sa.String(24), nullable=False),
        sa.Column("related_records_json", sa.JSON(), nullable=False),
        sa.Column("relevant_data_json", sa.JSON(), nullable=False),
        sa.Column("assigned_user_id", sa.String(36)),
        sa.Column("occurrence_count", sa.Integer(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("status IN ('OPEN','INVESTIGATING','RESOLVED','DISMISSED')", name="ck_exception_finding_status"),
        sa.CheckConstraint("severity IN ('INFORMATIONAL','LOW','MEDIUM','HIGH','CRITICAL')", name="ck_exception_finding_severity"),
        sa.CheckConstraint("explanation_source IN ('DETERMINISTIC','AI')", name="ck_exception_finding_explanation_source"),
        sa.UniqueConstraint("company_id", "id", name="uq_exception_findings_company_id_id"),
        sa.UniqueConstraint("company_id", "fingerprint", name="uq_exception_finding_fingerprint"),
        sa.ForeignKeyConstraint(["company_id", "latest_scan_id"], ["financial_intelligence_scans.company_id", "financial_intelligence_scans.id"], name="fk_exception_latest_scan_company", ondelete="NO ACTION"),
        sa.ForeignKeyConstraint(["company_id", "assigned_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_exception_assignee_membership", ondelete="NO ACTION"),
    )
    op.create_index("ix_exception_findings_company_id", "exception_findings", ["company_id"])
    op.create_index("ix_exception_company_status_severity", "exception_findings", ["company_id", "status", "severity"])
    op.create_index("ix_exception_company_type_seen", "exception_findings", ["company_id", "exception_type", "last_seen_at"])

    op.create_table("exception_finding_evidence",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("finding_id", sa.String(36), nullable=False),
        sa.Column("source_type", sa.String(64), nullable=False),
        sa.Column("source_id", sa.String(36), nullable=False),
        sa.Column("field_name", sa.String(100)),
        sa.Column("snapshot_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("company_id", "id", name="uq_exception_finding_evidence_company_id_id"),
        sa.UniqueConstraint("company_id", "finding_id", "source_type", "source_id", "field_name", name="uq_exception_evidence_source"),
        sa.ForeignKeyConstraint(["company_id", "finding_id"], ["exception_findings.company_id", "exception_findings.id"], name="fk_exception_evidence_finding_company", ondelete="CASCADE"),
    )
    op.create_index("ix_exception_finding_evidence_company_id", "exception_finding_evidence", ["company_id"])
    op.create_index("ix_exception_evidence_company_finding", "exception_finding_evidence", ["company_id", "finding_id"])

    op.create_table("exception_finding_history",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("finding_id", sa.String(36), nullable=False),
        sa.Column("actor_user_id", sa.String(36)),
        sa.Column("actor_type", sa.String(16), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("previous_status", sa.String(20)),
        sa.Column("new_status", sa.String(20)),
        sa.Column("explanation", sa.Text()),
        sa.Column("details_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("company_id", "id", name="uq_exception_finding_history_company_id_id"),
        sa.ForeignKeyConstraint(["company_id", "finding_id"], ["exception_findings.company_id", "exception_findings.id"], name="fk_exception_history_finding_company", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id", "actor_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_exception_history_actor_membership", ondelete="NO ACTION"),
    )
    op.create_index("ix_exception_finding_history_company_id", "exception_finding_history", ["company_id"])
    op.create_index("ix_exception_history_company_finding", "exception_finding_history", ["company_id", "finding_id", "created_at"])


def downgrade() -> None:
    op.drop_table("exception_finding_history")
    op.drop_table("exception_finding_evidence")
    op.drop_table("exception_findings")
    op.drop_table("financial_intelligence_scans")
