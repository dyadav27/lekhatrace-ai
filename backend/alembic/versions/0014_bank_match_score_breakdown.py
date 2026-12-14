"""Persist deterministic bank match score component breakdowns."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0014_bank_match_score_breakdown"
down_revision: Union[str, None] = "0013_ai_accounting_copilot"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("bank_reconciliation_candidates", sa.Column(
        "score_breakdown_json", sa.JSON(), nullable=False, server_default="{}"))


def downgrade() -> None:
    op.drop_column("bank_reconciliation_candidates", "score_breakdown_json")
