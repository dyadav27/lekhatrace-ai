"""Add company GST registrations and versioned return preparations."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0015_gst_return_preparation"
down_revision: Union[str, None] = "0014_bank_match_score_breakdown"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "gst_registrations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("gstin", sa.String(15), nullable=False),
        sa.Column("state_code", sa.String(2), nullable=False),
        sa.Column("display_name", sa.String(255)),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("company_id", "gstin", name="uq_gst_registration_company_gstin"),
        sa.UniqueConstraint("company_id", "id", name="uq_gst_registrations_company_id_id"),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.CheckConstraint("length(gstin) = 15", name="ck_gst_registration_gstin_length"),
    )
    op.create_index("ix_gst_registrations_gstin", "gst_registrations", ["gstin"])
    op.create_index("ix_gst_registrations_company_id", "gst_registrations", ["company_id"])
    bind = op.get_bind()
    companies = bind.execute(sa.text("SELECT id, gstin, state_code FROM companies")).mappings()
    for company in companies:
        bind.execute(sa.text(
            "INSERT INTO gst_registrations (id, company_id, gstin, state_code, is_active, created_at) "
            "VALUES (:id, :company_id, :gstin, :state_code, :active, CURRENT_TIMESTAMP)"
        ), {"id": company["id"], "company_id": company["id"], "gstin": company["gstin"],
            "state_code": company["state_code"], "active": True})

    op.create_table(
        "gst_return_preparations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("registration_id", sa.String(36), nullable=False),
        sa.Column("financial_year", sa.String(9), nullable=False),
        sa.Column("tax_period", sa.String(6), nullable=False),
        sa.Column("return_type", sa.String(8), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(24), nullable=False, server_default="DRAFT"),
        sa.Column("ruleset_version", sa.String(32), nullable=False),
        sa.Column("calculation_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("prepared_by_user_id", sa.String(36), nullable=False),
        sa.Column("reviewed_by_user_id", sa.String(36)),
        sa.Column("approved_by_user_id", sa.String(36)),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column("summary_json", sa.JSON(), nullable=False),
        sa.Column("sources_json", sa.JSON(), nullable=False),
        sa.Column("issues_json", sa.JSON(), nullable=False),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id", "registration_id"],
            ["gst_registrations.company_id", "gst_registrations.id"],
            name="fk_gst_return_registration_company", ondelete="NO ACTION"),
        sa.ForeignKeyConstraint(["company_id", "prepared_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_gst_return_preparer_company", ondelete="NO ACTION"),
        sa.ForeignKeyConstraint(["company_id", "reviewed_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_gst_return_reviewer_company", ondelete="NO ACTION"),
        sa.ForeignKeyConstraint(["company_id", "approved_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_gst_return_approver_company", ondelete="NO ACTION"),
        sa.UniqueConstraint("company_id", "registration_id", "tax_period", "return_type", "version",
            name="uq_gst_return_preparation_version"),
        sa.UniqueConstraint("company_id", "id", name="uq_gst_return_preparations_company_id_id"),
        sa.CheckConstraint("return_type IN ('GSTR1','GSTR3B')", name="ck_gst_return_type"),
        sa.CheckConstraint("status IN ('DRAFT','VALIDATION_REQUIRED','READY_FOR_REVIEW','REVIEWED','APPROVED','LOCKED','SUPERSEDED')", name="ck_gst_return_status"),
        sa.CheckConstraint("version >= 1", name="ck_gst_return_version_positive"),
    )
    op.create_index("ix_gst_return_preparations_registration_id", "gst_return_preparations", ["registration_id"])
    op.create_index("ix_gst_return_preparations_tax_period", "gst_return_preparations", ["tax_period"])
    op.create_index("ix_gst_return_preparations_company_id", "gst_return_preparations", ["company_id"])
    op.create_table(
        "gst_return_review_decisions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("preparation_id", sa.String(36), nullable=False),
        sa.Column("actor_user_id", sa.String(36), nullable=False),
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("previous_status", sa.String(24), nullable=False),
        sa.Column("new_status", sa.String(24), nullable=False),
        sa.Column("comments", sa.String(2000)),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id", "preparation_id"],
            ["gst_return_preparations.company_id", "gst_return_preparations.id"],
            name="fk_gst_return_decision_preparation_company", ondelete="NO ACTION"),
        sa.ForeignKeyConstraint(["company_id", "actor_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_gst_return_decision_actor_company", ondelete="NO ACTION"),
        sa.UniqueConstraint("company_id", "id", name="uq_gst_return_review_decisions_company_id_id"),
    )
    op.create_index("ix_gst_return_review_decisions_preparation_id", "gst_return_review_decisions", ["preparation_id"])
    op.create_index("ix_gst_return_review_decisions_company_id", "gst_return_review_decisions", ["company_id"])


def downgrade() -> None:
    op.drop_index("ix_gst_return_review_decisions_preparation_id", table_name="gst_return_review_decisions")
    op.drop_index("ix_gst_return_review_decisions_company_id", table_name="gst_return_review_decisions")
    op.drop_table("gst_return_review_decisions")
    op.drop_index("ix_gst_return_preparations_tax_period", table_name="gst_return_preparations")
    op.drop_index("ix_gst_return_preparations_registration_id", table_name="gst_return_preparations")
    op.drop_index("ix_gst_return_preparations_company_id", table_name="gst_return_preparations")
    op.drop_table("gst_return_preparations")
    op.drop_index("ix_gst_registrations_gstin", table_name="gst_registrations")
    op.drop_index("ix_gst_registrations_company_id", table_name="gst_registrations")
    op.drop_table("gst_registrations")
