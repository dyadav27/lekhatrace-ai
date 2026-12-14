from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.core.exceptions import ImmutabilityError, NotFoundError, ValidationError
from app.core.dependencies import TenantContext
from app.api.v1.inventory import ItemIn, create_item, items
from app.models.account import Account
from app.models.inventory import InventoryItem, InventoryUnit, StockMovement, Warehouse
from app.models.membership import CompanyMembership
from app.models.operations import OperationalWorkItem
from app.services.inventory import balance, post_movement
from app.services.financial_operations import monitor_company, process_pending_events
from tests.conftest import make_company, make_user


def _inventory_fixture(db):
    user = make_user(db, "inventory-owner@example.test")
    company = make_company(db, user)
    unit = InventoryUnit(company_id=company.id, code="PCS", display_name="Pieces")
    warehouse = Warehouse(company_id=company.id, code="MAIN", name="Main warehouse")
    db.add_all([unit, warehouse]); db.flush()
    asset = db.query(Account).filter_by(company_id=company.id, account_type="ASSET").first()
    item = InventoryItem(company_id=company.id, sku="SYN-1", name="Synthetic Widget", item_type="GOODS",
        stock_tracking_enabled=True, unit_id=unit.id, inventory_asset_account_id=asset.id, reorder_level=Decimal("2"))
    db.add(item); db.commit()
    return user, company, item, warehouse


def _post(db, user, company, item, warehouse, kind, qty, cost, key, days=0, related=None):
    return post_movement(db, company_id=company.id, actor_id=user.id, item_id=item.id, warehouse_id=warehouse.id,
        movement_type=kind, quantity=Decimal(qty), unit_cost=Decimal(cost) if cost is not None else None,
        movement_date=date.today() + timedelta(days=days), idempotency_key=key, source_type="TEST",
        source_id=key, related_movement_id=related)


def test_weighted_average_issue_and_negative_stock(db):
    user, company, item, wh = _inventory_fixture(db)
    _post(db, user, company, item, wh, "PURCHASE_RECEIPT", "2", "10", "r1")
    _post(db, user, company, item, wh, "PURCHASE_RECEIPT", "2", "20", "r2")
    issue = _post(db, user, company, item, wh, "SALES_ISSUE", "1", None, "i1")
    db.commit()
    assert issue.total_value_paise == 1500
    result = balance(db, company.id, item.id, wh.id)
    assert result["quantity"] == Decimal("3.0000")
    assert result["value_paise"] == 4500
    with pytest.raises(ValidationError, match="Insufficient stock"):
        _post(db, user, company, item, wh, "SALES_ISSUE", "4", None, "i2")


def test_idempotency_backdate_and_immutable_movement(db):
    user, company, item, wh = _inventory_fixture(db)
    row = _post(db, user, company, item, wh, "PURCHASE_RECEIPT", "3", "4.125", "same")
    db.commit()
    assert _post(db, user, company, item, wh, "PURCHASE_RECEIPT", "3", "4.125", "same").id == row.id
    with pytest.raises(ValidationError, match="Backdated"):
        _post(db, user, company, item, wh, "SALES_ISSUE", "1", None, "old", days=-1)
    row.quantity = Decimal("99")
    with pytest.raises(ImmutabilityError):
        db.flush()
    db.rollback()


def test_atomic_transfer_and_return_costs(db):
    user, company, item, source = _inventory_fixture(db)
    destination = Warehouse(company_id=company.id, code="AUX", name="Auxiliary")
    db.add(destination); db.flush()
    receipt = _post(db, user, company, item, source, "PURCHASE_RECEIPT", "4", "12.50", "receipt")
    db.flush()
    outbound = _post(db, user, company, item, source, "STOCK_TRANSFER_OUT", "2", None, "transfer:out")
    inbound = _post(db, user, company, item, destination, "STOCK_TRANSFER_IN", "2", outbound.unit_cost, "transfer:in", related=outbound.id)
    issue = _post(db, user, company, item, destination, "SALES_ISSUE", "1", None, "issue")
    returned = post_movement(db, company_id=company.id, actor_id=user.id, item_id=item.id, warehouse_id=destination.id,
        movement_type="SALES_RETURN", quantity=Decimal("1"), movement_date=date.today(), idempotency_key="sales-return",
        source_type="TEST", source_id="sales-return", related_movement_id=issue.id, unit_cost=Decimal("999"))
    purchase_return = post_movement(db, company_id=company.id, actor_id=user.id, item_id=item.id, warehouse_id=source.id,
        movement_type="PURCHASE_RETURN", quantity=Decimal("1"), movement_date=date.today(), idempotency_key="purchase-return",
        source_type="TEST", source_id="purchase-return", related_movement_id=receipt.id)
    db.commit()
    assert inbound.total_value_paise == outbound.total_value_paise == 2500
    assert returned.unit_cost == issue.unit_cost
    assert purchase_return.unit_cost == receipt.unit_cost
    assert balance(db, company.id, item.id, source.id)["quantity"] == Decimal("1.0000")
    assert balance(db, company.id, item.id, destination.id)["quantity"] == Decimal("2.0000")


def test_low_stock_uses_existing_operations_work_queue(db):
    user, company, item, _warehouse = _inventory_fixture(db)
    assert monitor_company(db, company_id=company.id) == 1
    assert process_pending_events(db, company_id=company.id, worker_id="inventory-test") == 1
    work = db.query(OperationalWorkItem).filter_by(company_id=company.id, work_type="INVENTORY_REVIEW").one()
    assert item.id in str(work.source_references_json)
    assert "threshold" in work.explanation


def test_inventory_api_tenant_boundary(db):
    owner = make_user(db, "tenant-one@example.test")
    company_one = make_company(db, owner, number=11)
    other_owner = make_user(db, "tenant-two@example.test")
    company_two = make_company(db, other_owner, number=12)
    foreign_unit = InventoryUnit(company_id=company_two.id, code="PCS", display_name="Pieces")
    db.add(foreign_unit); db.commit()
    membership = db.query(CompanyMembership).filter_by(company_id=company_one.id, user_id=owner.id).one()
    ctx = TenantContext(owner, company_one, company_one.id, membership, "OWNER")
    assert items(100, 0, ctx, db) == []
    with pytest.raises(NotFoundError):
        create_item(ItemIn(sku="FOREIGN", name="Foreign unit test", unit_id=foreign_unit.id,
            item_type="GOODS", stock_tracking_enabled=False, reorder_level=Decimal("0")), ctx, db)
