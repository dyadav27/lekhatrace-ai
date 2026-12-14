"""Tenant-scoped inventory master and immutable stock subledger.

Revision ID: 0018_inventory_accounting
Revises: 0017_financial_operations
"""
from typing import Sequence, Union
from uuid import uuid4
from datetime import datetime, timezone

from alembic import op

import app.models  # noqa: F401 - register inventory tables
from app.core.database import Base

revision: str = "0018_inventory_accounting"
down_revision: Union[str, None] = "0017_financial_operations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = (
    "inventory_categories", "inventory_units", "inventory_warehouses", "inventory_items",
    "invoice_line_inventory_mappings", "stock_movements", "inventory_adjustment_requests",
    "inventory_accounting_proposals",
)


def upgrade() -> None:
    bind = op.get_bind()
    for name in TABLES:
        Base.metadata.tables[name].create(bind=bind, checkfirst=True)
    units = Base.metadata.tables["inventory_units"]
    companies = bind.execute(__import__("sqlalchemy").text("SELECT id FROM companies")).scalars().all()
    defaults = (("NOS", "Numbers"), ("PCS", "Pieces"), ("KG", "Kilograms"), ("G", "Grams"),
                ("LTR", "Litres"), ("ML", "Millilitres"), ("MTR", "Metres"), ("BOX", "Box"), ("DOZEN", "Dozen"))
    for company_id in companies:
        for code, label in defaults:
            present = bind.execute(__import__("sqlalchemy").select(units.c.id).where(
                units.c.company_id == company_id, units.c.code == code)).first()
            if not present:
                bind.execute(units.insert().values(id=str(uuid4()), company_id=company_id, code=code,
                    display_name=label, is_active=True, is_system=True, created_at=datetime.now(timezone.utc)))
    if bind.dialect.name == "sqlite":
        op.execute("CREATE TRIGGER IF NOT EXISTS trg_stock_movement_immutable_update BEFORE UPDATE ON stock_movements BEGIN SELECT RAISE(ABORT, 'stock movements are immutable'); END")
        op.execute("CREATE TRIGGER IF NOT EXISTS trg_stock_movement_immutable_delete BEFORE DELETE ON stock_movements BEGIN SELECT RAISE(ABORT, 'stock movements are immutable'); END")
    elif bind.dialect.name == "postgresql":
        op.execute("CREATE FUNCTION reject_stock_movement_mutation() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'stock movements are immutable'; END; $$")
        op.execute("CREATE TRIGGER trg_stock_movement_immutable BEFORE UPDATE OR DELETE ON stock_movements FOR EACH ROW EXECUTE FUNCTION reject_stock_movement_mutation()")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS trg_stock_movement_immutable_delete")
        op.execute("DROP TRIGGER IF EXISTS trg_stock_movement_immutable_update")
    elif bind.dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS trg_stock_movement_immutable ON stock_movements")
        op.execute("DROP FUNCTION IF EXISTS reject_stock_movement_mutation()")
    for name in reversed(TABLES):
        Base.metadata.tables[name].drop(bind=bind, checkfirst=True)
