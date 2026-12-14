"""Tenant-scoped inventory master, stock ledger, and reports."""
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import TenantContext, get_tenant_context, require_roles
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.models.account import Account
from app.models.inventory import InventoryAdjustmentRequest, InventoryCategory, InventoryItem, InventoryUnit, InvoiceLineInventoryMapping, StockMovement, Warehouse
from app.models.invoice import Invoice, InvoiceLineItem
from app.models.invoice_processing import InvoiceProcessingJob
from app.models.journal import JournalEntry, JournalLine
from app.models.membership import UserRole
from app.models.base import utcnow
from app.services.inventory import balance, post_movement
from app.services.audit_service import record_audit_event

router = APIRouter()
EDIT_ROLES = (UserRole.OWNER, UserRole.ACCOUNTANT)


class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    parent_id: str | None = None


class UnitIn(BaseModel):
    code: str = Field(min_length=1, max_length=16)
    display_name: str = Field(min_length=1, max_length=64)


class WarehouseIn(BaseModel):
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=160)
    location_description: str | None = Field(default=None, max_length=500)


class ItemIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    category_id: str | None = None
    item_type: str = "GOODS"
    stock_tracking_enabled: bool = False
    unit_id: str
    hsn_sac_code: str | None = None
    purchase_account_id: str | None = None
    sales_account_id: str | None = None
    inventory_asset_account_id: str | None = None
    cogs_account_id: str | None = None
    reorder_level: Decimal = Decimal("0")


class MovementIn(BaseModel):
    item_id: str
    warehouse_id: str
    quantity: Decimal = Field(gt=0)
    unit_cost: Decimal | None = Field(default=None, ge=0)
    movement_date: date
    idempotency_key: str = Field(min_length=1, max_length=180)
    source_record_id: str = Field(min_length=1, max_length=36)
    related_movement_id: str | None = None


class TransferIn(BaseModel):
    item_id: str
    source_warehouse_id: str
    destination_warehouse_id: str
    quantity: Decimal = Field(gt=0)
    movement_date: date
    idempotency_key: str = Field(min_length=1, max_length=140)


class AdjustmentIn(BaseModel):
    item_id: str
    warehouse_id: str
    adjustment_type: str
    quantity: Decimal = Field(gt=0)
    unit_cost: Decimal = Field(ge=0)
    reason: str = Field(min_length=3, max_length=500)
    idempotency_key: str = Field(min_length=1, max_length=140)


class MappingIn(BaseModel):
    inventory_item_id: str | None = None
    mapping_kind: str
    decision: str = "CONFIRMED"
    review_note: str | None = None


def _dict(row):
    return {c.name: getattr(row, c.name) for c in row.__table__.columns}


@router.get("/categories")
def categories(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return [_dict(x) for x in db.execute(select(InventoryCategory).where(InventoryCategory.company_id == ctx.company_id).order_by(InventoryCategory.name)).scalars()]


@router.post("/categories", status_code=status.HTTP_201_CREATED)
def create_category(body: CategoryIn, ctx: TenantContext = Depends(require_roles(*EDIT_ROLES)), db: Session = Depends(get_db)):
    if body.parent_id and not db.execute(select(InventoryCategory.id).where(InventoryCategory.company_id == ctx.company_id, InventoryCategory.id == body.parent_id)).first():
        raise NotFoundError("Parent category not found in this company.")
    row = InventoryCategory(company_id=ctx.company_id, **body.model_dump()); db.add(row); db.commit(); db.refresh(row); return _dict(row)


@router.get("/units")
def units(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return [_dict(x) for x in db.execute(select(InventoryUnit).where(InventoryUnit.company_id == ctx.company_id).order_by(InventoryUnit.code)).scalars()]


@router.post("/units", status_code=status.HTTP_201_CREATED)
def create_unit(body: UnitIn, ctx: TenantContext = Depends(require_roles(*EDIT_ROLES)), db: Session = Depends(get_db)):
    row = InventoryUnit(company_id=ctx.company_id, code=body.code.upper(), display_name=body.display_name); db.add(row)
    try: db.commit()
    except Exception as exc: db.rollback(); raise ConflictError("Unit code already exists for this company.") from exc
    db.refresh(row); return _dict(row)


@router.get("/warehouses")
def warehouses(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return [_dict(x) for x in db.execute(select(Warehouse).where(Warehouse.company_id == ctx.company_id).order_by(Warehouse.code)).scalars()]


@router.post("/warehouses", status_code=status.HTTP_201_CREATED)
def create_warehouse(body: WarehouseIn, ctx: TenantContext = Depends(require_roles(*EDIT_ROLES)), db: Session = Depends(get_db)):
    row = Warehouse(company_id=ctx.company_id, **body.model_dump()); db.add(row)
    try: db.commit()
    except Exception as exc: db.rollback(); raise ConflictError("Warehouse code already exists for this company.") from exc
    db.refresh(row); return _dict(row)


@router.get("/items")
def items(limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0), ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    rows = db.execute(select(InventoryItem).where(InventoryItem.company_id == ctx.company_id).order_by(InventoryItem.sku).limit(limit).offset(offset)).scalars()
    return [_dict(x) for x in rows]


@router.post("/items", status_code=status.HTTP_201_CREATED)
def create_item(body: ItemIn, ctx: TenantContext = Depends(require_roles(*EDIT_ROLES)), db: Session = Depends(get_db)):
    data = body.model_dump()
    if data["item_type"] not in {"GOODS", "SERVICE"} or (data["item_type"] == "SERVICE" and data["stock_tracking_enabled"]): raise ValidationError("Services cannot be stock tracked; item type must be GOODS or SERVICE.")
    if data["reorder_level"] < 0: raise ValidationError("Reorder level cannot be negative.")
    unit = db.execute(select(InventoryUnit).where(InventoryUnit.company_id == ctx.company_id, InventoryUnit.id == data["unit_id"], InventoryUnit.is_active.is_(True))).scalar_one_or_none()
    if not unit: raise NotFoundError("Active unit not found in this company.")
    if data["category_id"] and not db.execute(select(InventoryCategory.id).where(InventoryCategory.company_id == ctx.company_id,
        InventoryCategory.id == data["category_id"], InventoryCategory.is_active.is_(True))).first(): raise NotFoundError("Active category not found in this company.")
    for field in ("purchase_account_id", "sales_account_id", "inventory_asset_account_id", "cogs_account_id"):
        aid = data[field]
        if not aid:
            data[field] = None
            continue
        account = db.execute(select(Account).where(Account.company_id == ctx.company_id, Account.id == aid, Account.is_active.is_(True))).scalar_one_or_none()
        if not account: raise NotFoundError("Account not found in this company.")
        expected = {"inventory_asset_account_id": "ASSET", "cogs_account_id": "EXPENSE"}.get(field)
        if expected and account.account_type != expected: raise ValidationError(f"{field.replace('_', ' ').title()} must reference an active {expected.lower()} account.")
    if data["stock_tracking_enabled"] and not data["inventory_asset_account_id"]: raise ValidationError("Stock-tracked goods require an inventory asset account.")
    row = InventoryItem(company_id=ctx.company_id, **data); db.add(row)
    try: db.commit()
    except Exception as exc: db.rollback(); raise ConflictError("SKU already exists or item configuration is invalid.") from exc
    db.refresh(row); return _dict(row)


@router.post("/movements/receipts", status_code=status.HTTP_201_CREATED)
def receipt(body: MovementIn, ctx: TenantContext = Depends(require_roles(*EDIT_ROLES)), db: Session = Depends(get_db)):
    row = post_movement(db, company_id=ctx.company_id, actor_id=ctx.user.id, item_id=body.item_id, warehouse_id=body.warehouse_id, movement_type="PURCHASE_RECEIPT", quantity=body.quantity, unit_cost=body.unit_cost, movement_date=body.movement_date, idempotency_key=body.idempotency_key, source_type="MANUAL_RECEIPT", source_id=body.source_record_id, related_movement_id=body.related_movement_id)
    db.commit(); return _dict(row)


@router.post("/movements/issues", status_code=status.HTTP_201_CREATED)
def issue(body: MovementIn, ctx: TenantContext = Depends(require_roles(*EDIT_ROLES)), db: Session = Depends(get_db)):
    row = post_movement(db, company_id=ctx.company_id, actor_id=ctx.user.id, item_id=body.item_id, warehouse_id=body.warehouse_id, movement_type="SALES_ISSUE", quantity=body.quantity, movement_date=body.movement_date, idempotency_key=body.idempotency_key, source_type="FULFILLMENT_CONFIRMATION", source_id=body.source_record_id)
    db.commit(); return _dict(row)


@router.post("/movements/returns", status_code=status.HTTP_201_CREATED)
def stock_return(body: MovementIn, movement_type: str = Query(pattern="^(SALES_RETURN|PURCHASE_RETURN)$"),
                 ctx: TenantContext = Depends(require_roles(*EDIT_ROLES)), db: Session = Depends(get_db)):
    row = post_movement(db, company_id=ctx.company_id, actor_id=ctx.user.id, item_id=body.item_id,
        warehouse_id=body.warehouse_id, movement_type=movement_type, quantity=body.quantity,
        unit_cost=None, movement_date=body.movement_date, idempotency_key=body.idempotency_key,
        source_type="RETURN", source_id=body.source_record_id, related_movement_id=body.related_movement_id)
    db.commit(); return _dict(row)


@router.post("/movements/opening", status_code=status.HTTP_201_CREATED)
def opening_stock(body: MovementIn, ctx: TenantContext = Depends(require_roles(UserRole.OWNER)), db: Session = Depends(get_db)):
    row = post_movement(db, company_id=ctx.company_id, actor_id=ctx.user.id, item_id=body.item_id,
        warehouse_id=body.warehouse_id, movement_type="OPENING_STOCK", quantity=body.quantity,
        unit_cost=body.unit_cost, movement_date=body.movement_date, idempotency_key=body.idempotency_key,
        source_type="APPROVED_OPENING_BALANCE", source_id=body.source_record_id)
    db.commit(); return _dict(row)


@router.post("/adjustments", status_code=status.HTTP_201_CREATED)
def request_adjustment(body: AdjustmentIn, ctx: TenantContext = Depends(require_roles(*EDIT_ROLES)), db: Session = Depends(get_db)):
    if body.adjustment_type not in {"STOCK_ADJUSTMENT_IN", "STOCK_ADJUSTMENT_OUT"}: raise ValidationError("Invalid stock adjustment type.")
    existing = db.execute(select(InventoryAdjustmentRequest).where(InventoryAdjustmentRequest.company_id == ctx.company_id,
        InventoryAdjustmentRequest.idempotency_key == body.idempotency_key)).scalar_one_or_none()
    if existing:
        if (existing.item_id, existing.warehouse_id, existing.adjustment_type, Decimal(existing.quantity), Decimal(existing.unit_cost)) == (body.item_id, body.warehouse_id, body.adjustment_type, body.quantity, body.unit_cost): return _dict(existing)
        raise ConflictError("Adjustment idempotency key was used for different request data.")
    row = InventoryAdjustmentRequest(company_id=ctx.company_id, item_id=body.item_id, warehouse_id=body.warehouse_id,
        adjustment_type=body.adjustment_type, quantity=body.quantity, unit_cost=body.unit_cost, reason=body.reason,
        requested_by_user_id=ctx.user.id, idempotency_key=body.idempotency_key)
    db.add(row); db.flush()
    record_audit_event(db, company_id=ctx.company_id, actor_user_id=ctx.user.id, actor_type="USER",
        action="INVENTORY_ADJUSTMENT_REQUESTED", entity_type="InventoryAdjustmentRequest", entity_id=row.id,
        summary="Requested a stock adjustment for review.", details_json={"item_id": row.item_id, "quantity": str(row.quantity), "reason": row.reason})
    db.commit(); db.refresh(row); return _dict(row)


@router.post("/adjustments/{request_id}/approve")
def approve_adjustment(request_id: str, idempotency_key: str = Query(min_length=1, max_length=180),
                       ctx: TenantContext = Depends(require_roles(UserRole.OWNER, UserRole.CA_REVIEWER)), db: Session = Depends(get_db)):
    row = db.execute(select(InventoryAdjustmentRequest).where(InventoryAdjustmentRequest.company_id == ctx.company_id,
        InventoryAdjustmentRequest.id == request_id).with_for_update()).scalar_one_or_none()
    if not row: raise NotFoundError("Adjustment request not found.")
    if row.status == "APPROVED": return _dict(row)
    if row.status != "PENDING" or row.requested_by_user_id == ctx.user.id: raise ValidationError("A different authorized reviewer must approve a pending request.")
    movement = post_movement(db, company_id=ctx.company_id, actor_id=ctx.user.id, item_id=row.item_id,
        warehouse_id=row.warehouse_id, movement_type=row.adjustment_type, quantity=Decimal(row.quantity),
        unit_cost=Decimal(row.unit_cost), movement_date=date.today(), idempotency_key=idempotency_key,
        source_type="APPROVED_ADJUSTMENT", source_id=row.id, metadata={"reason": row.reason})
    row.status = "APPROVED"; row.reviewed_by_user_id = ctx.user.id; row.reviewed_at = movement.created_at; row.movement_id = movement.id
    record_audit_event(db, company_id=ctx.company_id, actor_user_id=ctx.user.id, actor_type="USER",
        action="INVENTORY_ADJUSTMENT_APPROVED", entity_type="InventoryAdjustmentRequest", entity_id=row.id,
        summary="Approved a stock adjustment and recorded the compensating stock movement.", details_json={"movement_id": movement.id})
    db.commit(); db.refresh(row); return _dict(row)


@router.post("/adjustments/{request_id}/reject")
def reject_adjustment(request_id: str, ctx: TenantContext = Depends(require_roles(UserRole.OWNER, UserRole.CA_REVIEWER)), db: Session = Depends(get_db)):
    row = db.execute(select(InventoryAdjustmentRequest).where(InventoryAdjustmentRequest.company_id == ctx.company_id,
        InventoryAdjustmentRequest.id == request_id).with_for_update()).scalar_one_or_none()
    if not row: raise NotFoundError("Adjustment request not found.")
    if row.status != "PENDING" or row.requested_by_user_id == ctx.user.id: raise ValidationError("A different authorized reviewer must reject a pending request.")
    row.status = "REJECTED"; row.reviewed_by_user_id = ctx.user.id; row.reviewed_at = utcnow()
    record_audit_event(db, company_id=ctx.company_id, actor_user_id=ctx.user.id, actor_type="USER",
        action="INVENTORY_ADJUSTMENT_REJECTED", entity_type="InventoryAdjustmentRequest", entity_id=row.id,
        summary="Rejected a requested stock adjustment.")
    db.commit(); db.refresh(row); return _dict(row)


@router.post("/movements/transfers", status_code=status.HTTP_201_CREATED)
def transfer(body: TransferIn, ctx: TenantContext = Depends(require_roles(*EDIT_ROLES)), db: Session = Depends(get_db)):
    if body.source_warehouse_id == body.destination_warehouse_id: raise ValidationError("Source and destination warehouses must differ.")
    try:
        out = post_movement(db, company_id=ctx.company_id, actor_id=ctx.user.id, item_id=body.item_id, warehouse_id=body.source_warehouse_id, movement_type="STOCK_TRANSFER_OUT", quantity=body.quantity, movement_date=body.movement_date, idempotency_key=body.idempotency_key + ":out", source_type="TRANSFER", source_id=body.idempotency_key)
        inbound = post_movement(db, company_id=ctx.company_id, actor_id=ctx.user.id, item_id=body.item_id, warehouse_id=body.destination_warehouse_id, movement_type="STOCK_TRANSFER_IN", quantity=body.quantity, unit_cost=out.unit_cost, movement_date=body.movement_date, idempotency_key=body.idempotency_key + ":in", source_type="TRANSFER", source_id=body.idempotency_key, related_movement_id=out.id)
        db.commit()
    except Exception: db.rollback(); raise
    return {"outbound": _dict(out), "inbound": _dict(inbound)}


@router.get("/summary")
def summary(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    rows = db.execute(select(StockMovement.item_id, StockMovement.warehouse_id).where(StockMovement.company_id == ctx.company_id).distinct()).all()
    result = []
    for item_id, warehouse_id in rows:
        item = db.execute(select(InventoryItem).where(InventoryItem.company_id == ctx.company_id, InventoryItem.id == item_id)).scalar_one()
        wh = db.execute(select(Warehouse).where(Warehouse.company_id == ctx.company_id, Warehouse.id == warehouse_id)).scalar_one()
        b = balance(db, ctx.company_id, item_id, warehouse_id)
        result.append({"item_id": item_id, "sku": item.sku, "item_name": item.name, "warehouse_id": warehouse_id, "warehouse": wh.name, "quantity": str(b["quantity"]), "average_cost": str(b["average_cost"]), "value_paise": b["value_paise"], "last_movement_date": b["last_movement_date"], "below_reorder_level": b["quantity"] < item.reorder_level})
    return result


@router.get("/valuation")
def valuation(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    rows = summary(ctx, db)
    return {"as_of_date": date.today().isoformat(), "currency": "INR", "items": rows,
        "total_value_paise": sum(row["value_paise"] for row in rows)}


@router.get("/low-stock")
def low_stock(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    items = db.execute(select(InventoryItem).where(InventoryItem.company_id == ctx.company_id,
        InventoryItem.is_active.is_(True), InventoryItem.stock_tracking_enabled.is_(True),
        InventoryItem.reorder_level > 0).order_by(InventoryItem.sku)).scalars().all()
    result = []
    for item in items:
        warehouse_ids = db.execute(select(Warehouse.id).where(Warehouse.company_id == ctx.company_id,
            Warehouse.is_active.is_(True))).scalars().all()
        quantity = sum((balance(db, ctx.company_id, item.id, wid)["quantity"] for wid in warehouse_ids), Decimal("0"))
        if quantity < item.reorder_level:
            result.append({"item_id": item.id, "sku": item.sku, "item_name": item.name,
                "warehouse": "All warehouses", "quantity": str(quantity),
                "reorder_level": str(item.reorder_level), "below_reorder_level": True})
    return result


@router.get("/reconciliation")
def reconciliation(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    from collections import defaultdict
    subledger = defaultdict(int)
    item_ids = db.execute(select(InventoryItem).where(InventoryItem.company_id == ctx.company_id,
        InventoryItem.stock_tracking_enabled.is_(True), InventoryItem.inventory_asset_account_id.is_not(None))).scalars().all()
    for item in item_ids:
        pairs = db.execute(select(StockMovement.warehouse_id).where(StockMovement.company_id == ctx.company_id,
            StockMovement.item_id == item.id).distinct()).scalars().all()
        subledger[item.inventory_asset_account_id] += sum(balance(db, ctx.company_id, item.id, wid)["value_paise"] for wid in pairs)
    account_ids = set(subledger)
    if not account_ids: return {"items": [], "note": "No active stock items have an inventory asset account configured."}
    posted = db.execute(select(JournalLine.account_id, JournalLine.debit_amount, JournalLine.credit_amount)
        .join(JournalEntry, (JournalEntry.company_id == JournalLine.company_id) & (JournalEntry.id == JournalLine.journal_entry_id))
        .where(JournalLine.company_id == ctx.company_id, JournalEntry.status == "POSTED", JournalLine.account_id.in_(account_ids))).all()
    gl = defaultdict(Decimal)
    for account_id, debit, credit in posted: gl[account_id] += Decimal(debit) - Decimal(credit)
    accounts = {a.id: a for a in db.execute(select(Account).where(Account.company_id == ctx.company_id, Account.id.in_(account_ids))).scalars()}
    return {"items": [{"account_id": aid, "account_name": accounts[aid].name if aid in accounts else "Unsupported account",
        "subledger_paise": value, "posted_gl_paise": int(gl[aid] * 100),
        "difference_paise": value - int(gl[aid] * 100)} for aid, value in sorted(subledger.items())],
        "note": "Differences are informational; no automatic journal adjustment was created."}


@router.get("/ledger")
def ledger(limit: int = Query(200, ge=1, le=500), offset: int = Query(0, ge=0), ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    rows = db.execute(select(StockMovement).where(StockMovement.company_id == ctx.company_id).order_by(StockMovement.movement_date.desc(), StockMovement.created_at.desc()).limit(limit).offset(offset)).scalars()
    return [_dict(x) for x in rows]


@router.post("/invoice-lines/{line_id}/mapping")
def map_invoice_line(line_id: str, body: MappingIn, ctx: TenantContext = Depends(require_roles(*EDIT_ROLES)), db: Session = Depends(get_db)):
    line = db.execute(select(InvoiceLineItem).where(InvoiceLineItem.company_id == ctx.company_id, InvoiceLineItem.id == line_id)).scalar_one_or_none()
    if not line: raise NotFoundError("Invoice line not found.")
    job = db.execute(select(InvoiceProcessingJob.id).join(Invoice, Invoice.document_id == InvoiceProcessingJob.document_id).where(
        InvoiceProcessingJob.company_id == ctx.company_id, InvoiceProcessingJob.status == "REVIEWED", Invoice.id == line.invoice_id)).first()
    if not job: raise ValidationError("This invoice must be reviewed before inventory mapping.")
    if body.mapping_kind not in {"STOCK", "NON_STOCK", "SERVICE"} or body.decision not in {"CONFIRMED", "REJECTED", "PENDING"}: raise ValidationError("Invalid mapping decision.")
    if body.inventory_item_id:
        item = db.execute(select(InventoryItem).where(InventoryItem.company_id == ctx.company_id, InventoryItem.id == body.inventory_item_id, InventoryItem.is_active.is_(True))).scalar_one_or_none()
        if not item: raise NotFoundError("Inventory item not found in this company.")
        if body.mapping_kind == "SERVICE" and item.item_type != "SERVICE": raise ValidationError("Service mapping must reference a service item.")
        if body.mapping_kind == "STOCK" and (item.item_type != "GOODS" or not item.stock_tracking_enabled): raise ValidationError("Stock mapping requires an active stock-tracked goods item.")
        if body.mapping_kind == "NON_STOCK" and item.item_type != "GOODS": raise ValidationError("Non-stock purchase mapping requires a goods item.")
    row = db.execute(select(InvoiceLineInventoryMapping).where(InvoiceLineInventoryMapping.company_id == ctx.company_id, InvoiceLineInventoryMapping.invoice_line_id == line_id)).scalar_one_or_none()
    values = dict(inventory_item_id=body.inventory_item_id, mapping_kind=body.mapping_kind, status=body.decision, reviewed_by_user_id=ctx.user.id if body.decision != "PENDING" else None, review_note=body.review_note, recommendation_source="HUMAN")
    if row: [setattr(row, k, v) for k, v in values.items()]
    else: row = InvoiceLineInventoryMapping(company_id=ctx.company_id, invoice_line_id=line_id, **values); db.add(row)
    db.flush()
    record_audit_event(db, company_id=ctx.company_id, actor_user_id=ctx.user.id, actor_type="USER",
        action="INVOICE_LINE_INVENTORY_MAPPING_REVIEWED", entity_type="InvoiceLineInventoryMapping", entity_id=row.id,
        summary="Recorded a human inventory mapping decision.", invoice_id=line.invoice_id,
        details_json={"mapping_kind": row.mapping_kind, "status": row.status, "inventory_item_id": row.inventory_item_id})
    db.commit(); db.refresh(row); return _dict(row)


@router.post("/invoice-lines/{line_id}/receive", status_code=status.HTTP_201_CREATED)
def receive_invoice_line(line_id: str, warehouse_id: str, idempotency_key: str = Query(min_length=1, max_length=180),
                         ctx: TenantContext = Depends(require_roles(*EDIT_ROLES)), db: Session = Depends(get_db)):
    line = db.execute(select(InvoiceLineItem).where(InvoiceLineItem.company_id == ctx.company_id, InvoiceLineItem.id == line_id)).scalar_one_or_none()
    mapping = db.execute(select(InvoiceLineInventoryMapping).where(InvoiceLineInventoryMapping.company_id == ctx.company_id,
        InvoiceLineInventoryMapping.invoice_line_id == line_id, InvoiceLineInventoryMapping.status == "CONFIRMED",
        InvoiceLineInventoryMapping.mapping_kind == "STOCK")).scalar_one_or_none()
    invoice = db.execute(select(Invoice).where(Invoice.company_id == ctx.company_id, Invoice.id == line.invoice_id)).scalar_one_or_none() if line else None
    reviewed = db.execute(select(InvoiceProcessingJob.id).join(Invoice, Invoice.document_id == InvoiceProcessingJob.document_id).where(
        InvoiceProcessingJob.company_id == ctx.company_id, InvoiceProcessingJob.status == "REVIEWED", Invoice.id == line.invoice_id)).first() if line else None
    if not line or not mapping or not invoice or not reviewed or not mapping.inventory_item_id:
        raise ValidationError("A reviewed invoice line with a confirmed stock item mapping is required.")
    if not line.quantity or line.quantity <= 0: raise ValidationError("Invoice line has no usable positive quantity.")
    row = post_movement(db, company_id=ctx.company_id, actor_id=ctx.user.id, item_id=mapping.inventory_item_id,
        warehouse_id=warehouse_id, movement_type="PURCHASE_RECEIPT", quantity=Decimal(line.quantity),
        unit_cost=Decimal(line.unit_price), movement_date=invoice.invoice_date, idempotency_key=idempotency_key,
        source_type="PURCHASE_INVOICE_LINE", source_id=invoice.id, invoice_line_id=line.id,
        metadata={"mapping_id": mapping.id, "invoice_id": invoice.id})
    db.commit(); return _dict(row)
