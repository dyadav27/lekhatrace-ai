"""Deterministic weighted-average stock ledger operations."""
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.models.inventory import InventoryItem, StockMovement, Warehouse

PAISE = Decimal("1")


def _money_paise(value: Decimal) -> int:
    return int((value * 100).quantize(PAISE, rounding=ROUND_HALF_UP))


def movements_for(db: Session, company_id: str, item_id: str, warehouse_id: str) -> list[StockMovement]:
    return list(db.execute(select(StockMovement).where(
        StockMovement.company_id == company_id, StockMovement.item_id == item_id,
        StockMovement.warehouse_id == warehouse_id,
    ).order_by(StockMovement.movement_date, StockMovement.created_at, StockMovement.id)).scalars())


def balance(db: Session, company_id: str, item_id: str, warehouse_id: str) -> dict:
    qty = Decimal("0")
    value = 0
    rows = movements_for(db, company_id, item_id, warehouse_id)
    for row in rows:
        q = Decimal(row.quantity)
        v = int(row.total_value_paise)
        if row.movement_type in {"OPENING_STOCK", "PURCHASE_RECEIPT", "SALES_RETURN", "STOCK_ADJUSTMENT_IN", "STOCK_TRANSFER_IN"}:
            qty += q
            value += v
        else:
            qty -= q
            value -= v
    if qty < 0 or value < 0:
        raise ValidationError("Inventory ledger contains an invalid negative balance.")
    avg = Decimal(value) / Decimal(100) / qty if qty else Decimal("0")
    return {"quantity": qty, "value_paise": value, "average_cost": avg, "last_movement_date": rows[-1].movement_date if rows else None}


def post_movement(db: Session, *, company_id: str, actor_id: str, item_id: str, warehouse_id: str,
                  movement_type: str, quantity: Decimal, movement_date: date, idempotency_key: str,
                  source_type: str, source_id: str, unit_cost: Decimal | None = None,
                  related_movement_id: str | None = None, invoice_line_id: str | None = None,
                  metadata: dict | None = None) -> StockMovement:
    if quantity <= 0 or not idempotency_key.strip():
        raise ValidationError("Quantity must be positive and an idempotency key is required.")
    prior = db.execute(select(StockMovement).where(StockMovement.company_id == company_id,
        StockMovement.idempotency_key == idempotency_key)).scalar_one_or_none()
    if prior:
        if (prior.item_id, prior.warehouse_id, prior.movement_type, Decimal(prior.quantity), prior.source_record_id,
            prior.source_document_type, prior.movement_date, prior.source_invoice_line_id) == (item_id, warehouse_id,
            movement_type, quantity, source_id, source_type, movement_date, invoice_line_id):
            return prior
        raise ConflictError("Idempotency key was already used for a different stock movement.")
    item = db.execute(select(InventoryItem).where(InventoryItem.company_id == company_id,
        InventoryItem.id == item_id, InventoryItem.is_active.is_(True)).with_for_update()).scalar_one_or_none()
    warehouse = db.execute(select(Warehouse).where(Warehouse.company_id == company_id,
        Warehouse.id == warehouse_id, Warehouse.is_active.is_(True))).scalar_one_or_none()
    if not item or not warehouse:
        raise NotFoundError("Active inventory item or warehouse was not found in this company.")
    if item.item_type != "GOODS" or not item.stock_tracking_enabled:
        raise ValidationError("Only stock-tracked goods can create stock movements.")
    rows = movements_for(db, company_id, item_id, warehouse_id)
    if rows and movement_date < rows[-1].movement_date:
        raise ValidationError("Backdated stock movements are not supported; use today's date or a compensating movement.")
    current = balance(db, company_id, item_id, warehouse_id)
    incoming = movement_type in {"OPENING_STOCK", "PURCHASE_RECEIPT", "SALES_RETURN", "STOCK_ADJUSTMENT_IN", "STOCK_TRANSFER_IN"}
    if incoming:
        if movement_type == "SALES_RETURN":
            original = db.execute(select(StockMovement).where(StockMovement.company_id == company_id,
                StockMovement.id == related_movement_id, StockMovement.movement_type == "SALES_ISSUE")).scalar_one_or_none()
            if not original:
                raise ValidationError("Sales return must reference an original sales issue.")
            returned = db.execute(select(func.coalesce(func.sum(StockMovement.quantity), 0)).where(
                StockMovement.company_id == company_id, StockMovement.related_movement_id == original.id,
                StockMovement.movement_type == "SALES_RETURN")).scalar_one()
            if Decimal(returned) + quantity > Decimal(original.quantity):
                raise ValidationError("Sales return quantity exceeds the referenced issue quantity.")
            unit_cost = Decimal(original.total_value_paise) / Decimal(100) / Decimal(original.quantity)
        if unit_cost is None or unit_cost < 0:
            raise ValidationError("A non-negative unit cost is required for inbound stock.")
        value = _money_paise(quantity * unit_cost)
        stored_cost = unit_cost
    else:
        if current["quantity"] < quantity:
            raise ValidationError("Insufficient stock; negative stock is not permitted.")
        if movement_type == "PURCHASE_RETURN":
            if not related_movement_id:
                raise ValidationError("Purchase return must reference its original purchase receipt.")
            original = db.execute(select(StockMovement).where(StockMovement.company_id == company_id,
                StockMovement.id == related_movement_id, StockMovement.movement_type == "PURCHASE_RECEIPT")).scalar_one_or_none()
            if not original:
                raise ValidationError("Purchase return reference is invalid.")
            returned = db.execute(select(func.coalesce(func.sum(StockMovement.quantity), 0)).where(
                StockMovement.company_id == company_id, StockMovement.related_movement_id == original.id,
                StockMovement.movement_type == "PURCHASE_RETURN")).scalar_one()
            if Decimal(returned) + quantity > Decimal(original.quantity):
                raise ValidationError("Purchase return quantity exceeds the referenced receipt quantity.")
            stored_cost = Decimal(original.total_value_paise) / Decimal(100) / Decimal(original.quantity)
        else:
            stored_cost = current["average_cost"]
        value = min(current["value_paise"], _money_paise(quantity * stored_cost))
    record = StockMovement(company_id=company_id, item_id=item_id, warehouse_id=warehouse_id,
        movement_type=movement_type, quantity=quantity, unit_id=item.unit_id,
        unit_cost=stored_cost, total_value_paise=value, movement_date=movement_date,
        source_document_type=source_type, source_record_id=source_id,
        source_invoice_line_id=invoice_line_id, related_movement_id=related_movement_id,
        idempotency_key=idempotency_key, created_by_user_id=actor_id, audit_metadata_json=metadata or {})
    db.add(record)
    db.flush()
    return record


def create_inventory_accounting_proposal(db: Session, movement: StockMovement, actor_id: str):
    """Create an idempotent existing-Voucher proposal; never approve or post it."""
    from app.models.account import Account
    from app.models.inventory import InventoryAccountingProposal
    from app.models.invoice import InvoiceLineItem
    from app.models.voucher import Voucher, VoucherLine, VoucherStatus
    from app.services.audit_service import record_audit_event

    if movement.movement_type in {"STOCK_TRANSFER_IN", "STOCK_TRANSFER_OUT"}:
        return None
    proposal = db.execute(select(InventoryAccountingProposal).where(
        InventoryAccountingProposal.company_id == movement.company_id,
        InventoryAccountingProposal.movement_id == movement.id)).scalar_one_or_none()
    if proposal:
        return proposal
    item = db.execute(select(InventoryItem).where(InventoryItem.company_id == movement.company_id,
        InventoryItem.id == movement.item_id)).scalar_one()
    asset = db.execute(select(Account).where(Account.company_id == movement.company_id,
        Account.id == item.inventory_asset_account_id, Account.account_type == "ASSET", Account.is_active.is_(True))).scalar_one_or_none()
    is_inbound = movement.movement_type in {"OPENING_STOCK", "PURCHASE_RECEIPT", "SALES_RETURN", "STOCK_ADJUSTMENT_IN"}
    if movement.movement_type == "OPENING_STOCK":
        counter = db.execute(select(Account).where(Account.company_id == movement.company_id,
            Account.code == "3100", Account.account_type == "EQUITY", Account.is_active.is_(True))).scalar_one_or_none()
        debit, credit = asset, counter
    elif movement.movement_type in {"PURCHASE_RECEIPT", "PURCHASE_RETURN", "STOCK_ADJUSTMENT_IN"}:
        counter = db.execute(select(Account).where(Account.company_id == movement.company_id,
            Account.id == item.purchase_account_id, Account.account_type == "EXPENSE", Account.is_active.is_(True))).scalar_one_or_none()
        # Prefer the original invoice's reviewed expense classification when present.
        if movement.source_invoice_line_id:
            source_line = db.execute(select(InvoiceLineItem).where(InvoiceLineItem.company_id == movement.company_id,
                InvoiceLineItem.id == movement.source_invoice_line_id)).scalar_one_or_none()
            if source_line:
                invoice_voucher = db.execute(select(Voucher).where(Voucher.company_id == movement.company_id,
                    Voucher.invoice_id == source_line.invoice_id).order_by(Voucher.created_at.desc())).scalars().first()
                if invoice_voucher:
                    from app.models.voucher import VoucherLine as ExistingVoucherLine
                    source_voucher_line = db.execute(select(ExistingVoucherLine).join(Voucher,
                        (Voucher.company_id == ExistingVoucherLine.company_id) & (Voucher.id == ExistingVoucherLine.voucher_id))
                        .where(ExistingVoucherLine.company_id == movement.company_id,
                            ExistingVoucherLine.voucher_id == invoice_voucher.id,
                            ExistingVoucherLine.source_invoice_line_id == source_line.id,
                            ExistingVoucherLine.debit_amount > 0)).scalars().first()
                    if source_voucher_line:
                        candidate = db.execute(select(Account).where(Account.company_id == movement.company_id,
                            Account.id == source_voucher_line.account_id, Account.account_type == "EXPENSE",
                            Account.is_active.is_(True))).scalar_one_or_none()
                        if candidate: counter = candidate
        debit, credit = (asset, counter) if is_inbound else (counter, asset)
    else:  # sales issues and sales returns reclass COGS against inventory asset
        counter = db.execute(select(Account).where(Account.company_id == movement.company_id,
            Account.id == item.cogs_account_id, Account.account_type == "EXPENSE", Account.is_active.is_(True))).scalar_one_or_none()
        debit, credit = (asset, counter) if movement.movement_type == "SALES_RETURN" else (counter, asset)
    amount = Decimal(movement.total_value_paise) / Decimal(100)
    explanation = ("Inventory recognition/reclassification only; no payable entry is created. Existing invoice payable recognition remains in its invoice voucher." if movement.movement_type == "PURCHASE_RECEIPT"
                   else "Inventory cost reclassification proposal; human voucher approval is required and no journal was posted.")
    proposal = InventoryAccountingProposal(company_id=movement.company_id, movement_id=movement.id,
        debit_account_id=debit.id if debit else None, credit_account_id=credit.id if credit else None,
        amount_paise=movement.total_value_paise, status="REVIEW_REQUIRED" if not (debit and credit) else "VOUCHER_PROPOSED",
        explanation=explanation if debit and credit else explanation + " Configure eligible item accounts before preparing this proposal.",
        prepared_by_user_id=actor_id)
    db.add(proposal); db.flush()
    if not debit or not credit:
        return proposal
    invoice_id = None
    if movement.source_invoice_line_id:
        source_line = db.execute(select(InvoiceLineItem).where(InvoiceLineItem.company_id == movement.company_id,
            InvoiceLineItem.id == movement.source_invoice_line_id)).scalar_one_or_none()
        invoice_id = source_line.invoice_id if source_line else None
    voucher = Voucher(company_id=movement.company_id, invoice_id=None,
        voucher_number=f"INV-{movement.id}"[:64], voucher_type="INVENTORY", voucher_date=movement.movement_date,
        narration=f"Inventory {movement.movement_type.lower().replace('_', ' ')} · {item.sku}",
        total_debit=amount, total_credit=amount, status=VoucherStatus.PROPOSED.value,
        generated_by=actor_id, gst_treatment="INELIGIBLE")
    db.add(voucher); db.flush()
    line_source = movement.source_invoice_line_id
    evidence = {"movement_id": movement.id, "source_type": movement.source_document_type,
        "source_record_id": movement.source_record_id, "invoice_id": invoice_id,
        "related_movement_id": movement.related_movement_id}
    db.add_all([
        VoucherLine(company_id=movement.company_id, voucher_id=voucher.id, line_number=1,
            account_id=debit.id, debit_amount=amount, credit_amount=Decimal("0"),
            description="Inventory debit", source_invoice_line_id=line_source,
            source_evidence_json=evidence, classification_reason=explanation),
        VoucherLine(company_id=movement.company_id, voucher_id=voucher.id, line_number=2,
            account_id=credit.id, debit_amount=Decimal("0"), credit_amount=amount,
            description="Inventory offset", source_invoice_line_id=line_source,
            source_evidence_json=evidence, classification_reason=explanation),
    ])
    proposal.voucher_id = voucher.id
    record_audit_event(db, company_id=movement.company_id, actor_user_id=actor_id, actor_type="USER",
        action="INVENTORY_VOUCHER_PROPOSED", entity_type="InventoryAccountingProposal", entity_id=proposal.id,
        summary="Created a balanced inventory voucher proposal requiring human approval.",
        invoice_id=invoice_id, details_json={"movement_id": movement.id, "voucher_id": voucher.id,
            "amount_paise": movement.total_value_paise, "debit_account_id": debit.id, "credit_account_id": credit.id})
    db.flush()
    return proposal
