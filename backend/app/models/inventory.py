"""Tenant-scoped inventory master data and immutable stock subledger."""
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKeyConstraint,
                        Index, JSON, Numeric, String, Text, UniqueConstraint, event)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.core.exceptions import ImmutabilityError
from app.models.base import TenantMixin, new_uuid, utcnow


class InventoryCategory(TenantMixin, Base):
    __tablename__ = "inventory_categories"
    __table_args__ = TenantMixin.tenant_table_args(__tablename__,
        UniqueConstraint("company_id", "name", name="uq_inventory_category_name"),
        TenantMixin.tenant_fk("parent_id", "inventory_categories", name="fk_inventory_category_parent_company"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500))
    parent_id: Mapped[str | None] = mapped_column(String(36))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class InventoryUnit(TenantMixin, Base):
    __tablename__ = "inventory_units"
    __table_args__ = TenantMixin.tenant_table_args(__tablename__,
        UniqueConstraint("company_id", "code", name="uq_inventory_unit_code"),
        CheckConstraint("length(code) BETWEEN 1 AND 16", name="ck_inventory_unit_code_length"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    code: Mapped[str] = mapped_column(String(16), nullable=False)
    display_name: Mapped[str] = mapped_column(String(64), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class Warehouse(TenantMixin, Base):
    __tablename__ = "inventory_warehouses"
    __table_args__ = TenantMixin.tenant_table_args(__tablename__,
        UniqueConstraint("company_id", "code", name="uq_inventory_warehouse_code"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    location_description: Mapped[str | None] = mapped_column(String(500))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class InventoryItem(TenantMixin, Base):
    __tablename__ = "inventory_items"
    __table_args__ = TenantMixin.tenant_table_args(__tablename__,
        UniqueConstraint("company_id", "sku", name="uq_inventory_item_sku"),
        TenantMixin.tenant_fk("category_id", "inventory_categories", name="fk_inventory_item_category_company"),
        TenantMixin.tenant_fk("unit_id", "inventory_units", name="fk_inventory_item_unit_company"),
        ForeignKeyConstraint(["company_id", "purchase_account_id"], ["accounts.company_id", "accounts.id"], name="fk_inventory_item_purchase_account_company"),
        ForeignKeyConstraint(["company_id", "sales_account_id"], ["accounts.company_id", "accounts.id"], name="fk_inventory_item_sales_account_company"),
        ForeignKeyConstraint(["company_id", "inventory_asset_account_id"], ["accounts.company_id", "accounts.id"], name="fk_inventory_item_asset_account_company"),
        ForeignKeyConstraint(["company_id", "cogs_account_id"], ["accounts.company_id", "accounts.id"], name="fk_inventory_item_cogs_account_company"),
        CheckConstraint("item_type IN ('GOODS','SERVICE')", name="ck_inventory_item_type"),
        CheckConstraint("item_type = 'GOODS' OR stock_tracking_enabled = 0", name="ck_inventory_service_nonstock"),
        CheckConstraint("stock_tracking_enabled = 0 OR inventory_asset_account_id IS NOT NULL", name="ck_inventory_asset_account_required"),
        CheckConstraint("reorder_level >= 0", name="ck_inventory_reorder_nonnegative"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(String(1000))
    category_id: Mapped[str | None] = mapped_column(String(36))
    item_type: Mapped[str] = mapped_column(String(12), nullable=False, default="GOODS")
    stock_tracking_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    unit_id: Mapped[str] = mapped_column(String(36), nullable=False)
    hsn_sac_code: Mapped[str | None] = mapped_column(String(20))
    purchase_account_id: Mapped[str | None] = mapped_column(String(36))
    sales_account_id: Mapped[str | None] = mapped_column(String(36))
    inventory_asset_account_id: Mapped[str | None] = mapped_column(String(36))
    cogs_account_id: Mapped[str | None] = mapped_column(String(36))
    reorder_level: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False, default=Decimal("0"))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class InvoiceLineInventoryMapping(TenantMixin, Base):
    __tablename__ = "invoice_line_inventory_mappings"
    __table_args__ = TenantMixin.tenant_table_args(__tablename__,
        TenantMixin.tenant_fk("invoice_line_id", "invoice_line_items", name="fk_inventory_mapping_line_company"),
        TenantMixin.tenant_fk("inventory_item_id", "inventory_items", name="fk_inventory_mapping_item_company"),
        ForeignKeyConstraint(["company_id", "reviewed_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_inventory_mapping_reviewer_company"),
        UniqueConstraint("company_id", "invoice_line_id", name="uq_inventory_mapping_invoice_line"),
        CheckConstraint("mapping_kind IN ('STOCK','NON_STOCK','SERVICE')", name="ck_inventory_mapping_kind"),
        CheckConstraint("status IN ('PENDING','CONFIRMED','REJECTED')", name="ck_inventory_mapping_status"),
        CheckConstraint("status != 'CONFIRMED' OR (inventory_item_id IS NOT NULL AND reviewed_by_user_id IS NOT NULL)", name="ck_inventory_mapping_confirmed_review"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    invoice_line_id: Mapped[str] = mapped_column(String(36), nullable=False)
    inventory_item_id: Mapped[str | None] = mapped_column(String(36))
    mapping_kind: Mapped[str] = mapped_column(String(12), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING")
    recommendation_source: Mapped[str] = mapped_column(String(24), nullable=False, default="HUMAN")
    provider_name: Mapped[str | None] = mapped_column(String(64))
    model_name: Mapped[str | None] = mapped_column(String(100))
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    reviewed_by_user_id: Mapped[str | None] = mapped_column(String(36))
    review_note: Mapped[str | None] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class InventoryAdjustmentRequest(TenantMixin, Base):
    __tablename__ = "inventory_adjustment_requests"
    __table_args__ = TenantMixin.tenant_table_args(__tablename__,
        TenantMixin.tenant_fk("item_id", "inventory_items", name="fk_inventory_adjust_item_company"),
        TenantMixin.tenant_fk("warehouse_id", "inventory_warehouses", name="fk_inventory_adjust_warehouse_company"),
        ForeignKeyConstraint(["company_id", "requested_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_inventory_adjust_requester_company"),
        ForeignKeyConstraint(["company_id", "reviewed_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_inventory_adjust_reviewer_company"),
        TenantMixin.tenant_fk("movement_id", "stock_movements", name="fk_inventory_adjust_movement_company"),
        UniqueConstraint("company_id", "idempotency_key", name="uq_inventory_adjust_idempotency"),
        CheckConstraint("adjustment_type IN ('STOCK_ADJUSTMENT_IN','STOCK_ADJUSTMENT_OUT')", name="ck_inventory_adjust_type"),
        CheckConstraint("status IN ('PENDING','APPROVED','REJECTED')", name="ck_inventory_adjust_status"),
        CheckConstraint("quantity > 0 AND unit_cost >= 0", name="ck_inventory_adjust_values"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    item_id: Mapped[str] = mapped_column(String(36), nullable=False)
    warehouse_id: Mapped[str] = mapped_column(String(36), nullable=False)
    adjustment_type: Mapped[str] = mapped_column(String(24), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    supporting_note: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str] = mapped_column(String(140), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING")
    requested_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    reviewed_by_user_id: Mapped[str | None] = mapped_column(String(36))
    movement_id: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StockMovement(TenantMixin, Base):
    __tablename__ = "stock_movements"
    __table_args__ = TenantMixin.tenant_table_args(__tablename__,
        TenantMixin.tenant_fk("item_id", "inventory_items", name="fk_stock_movement_item_company"),
        TenantMixin.tenant_fk("warehouse_id", "inventory_warehouses", name="fk_stock_movement_warehouse_company"),
        TenantMixin.tenant_fk("unit_id", "inventory_units", name="fk_stock_movement_unit_company"),
        TenantMixin.tenant_fk("source_invoice_line_id", "invoice_line_items", name="fk_stock_movement_invoice_line_company"),
        TenantMixin.tenant_fk("related_movement_id", "stock_movements", name="fk_stock_movement_related_company"),
        ForeignKeyConstraint(["company_id", "created_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_stock_movement_creator_company"),
        UniqueConstraint("company_id", "idempotency_key", name="uq_stock_movement_idempotency"),
        UniqueConstraint("company_id", "source_document_type", "source_record_id", "movement_type",
                         "item_id", "warehouse_id", "source_invoice_line_id", name="uq_stock_movement_source"),
        CheckConstraint("movement_type IN ('OPENING_STOCK','PURCHASE_RECEIPT','SALES_ISSUE','SALES_RETURN','PURCHASE_RETURN','STOCK_ADJUSTMENT_IN','STOCK_ADJUSTMENT_OUT','STOCK_TRANSFER_IN','STOCK_TRANSFER_OUT')", name="ck_stock_movement_type"),
        CheckConstraint("quantity > 0 AND unit_cost >= 0 AND total_value_paise >= 0", name="ck_stock_movement_values"),
        Index("ix_stock_movement_item_date", "company_id", "item_id", "warehouse_id", "movement_date", "created_at"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    item_id: Mapped[str] = mapped_column(String(36), nullable=False)
    warehouse_id: Mapped[str] = mapped_column(String(36), nullable=False)
    movement_type: Mapped[str] = mapped_column(String(24), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    unit_id: Mapped[str] = mapped_column(String(36), nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    total_value_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    movement_date: Mapped[date] = mapped_column(Date, nullable=False)
    source_document_type: Mapped[str] = mapped_column(String(48), nullable=False)
    source_record_id: Mapped[str] = mapped_column(String(36), nullable=False)
    source_invoice_line_id: Mapped[str | None] = mapped_column(String(36))
    related_movement_id: Mapped[str | None] = mapped_column(String(36))
    idempotency_key: Mapped[str] = mapped_column(String(180), nullable=False)
    created_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    audit_metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class InventoryAccountingProposal(TenantMixin, Base):
    __tablename__ = "inventory_accounting_proposals"
    __table_args__ = TenantMixin.tenant_table_args(__tablename__,
        TenantMixin.tenant_fk("movement_id", "stock_movements", name="fk_inventory_proposal_movement_company"),
        TenantMixin.tenant_fk("voucher_id", "vouchers", name="fk_inventory_proposal_voucher_company"),
        ForeignKeyConstraint(["company_id", "debit_account_id"], ["accounts.company_id", "accounts.id"], name="fk_inventory_proposal_debit_account_company"),
        ForeignKeyConstraint(["company_id", "credit_account_id"], ["accounts.company_id", "accounts.id"], name="fk_inventory_proposal_credit_account_company"),
        ForeignKeyConstraint(["company_id", "prepared_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_inventory_proposal_preparer_company"),
        UniqueConstraint("company_id", "movement_id", name="uq_inventory_proposal_movement"),
        CheckConstraint("amount_paise >= 0", name="ck_inventory_proposal_amount"),
        CheckConstraint("status IN ('REVIEW_REQUIRED','REJECTED','LINKED_TO_EXISTING_VOUCHER','VOUCHER_PROPOSED','VOUCHER_APPROVED')", name="ck_inventory_proposal_status"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    movement_id: Mapped[str] = mapped_column(String(36), nullable=False)
    voucher_id: Mapped[str | None] = mapped_column(String(36))
    debit_account_id: Mapped[str | None] = mapped_column(String(36))
    credit_account_id: Mapped[str | None] = mapped_column(String(36))
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="REVIEW_REQUIRED")
    explanation: Mapped[str] = mapped_column(String(1000), nullable=False)
    prepared_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


@event.listens_for(StockMovement, "before_update")
def _immutable_stock_movement_update(_mapper, _connection, _target) -> None:
    raise ImmutabilityError("Stock movements are immutable; post a compensating movement instead.")


@event.listens_for(StockMovement, "before_delete")
def _immutable_stock_movement_delete(_mapper, _connection, _target) -> None:
    raise ImmutabilityError("Stock movements cannot be deleted; post a compensating movement instead.")
