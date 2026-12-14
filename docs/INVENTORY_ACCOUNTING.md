# Inventory Accounting

## Architecture and boundaries

Inventory is an extension of the existing FastAPI, SQLAlchemy, Alembic and React application. All inventory entities carry `company_id`; relationships to items, units, warehouses, accounts, invoice lines and membership actors use company-scoped composite foreign keys. The module does not introduce another workflow engine. Existing M19 operations can emit idempotent low-stock work items.

## Data model

`InventoryCategory`, `InventoryUnit`, `Warehouse`, and `InventoryItem` hold company master data. Items distinguish GOODS and SERVICE and explicitly opt in to stock tracking. `InvoiceLineInventoryMapping` stores a human decision against the existing invoice line. `StockMovement` is append-only. `InventoryAdjustmentRequest` models separate request and authorized approval steps. `InventoryAccountingProposal` is proposal-ready metadata and does not write a voucher or journal.

## Movement lifecycle and valuation

Receipts, issues and transfers are explicit authenticated actions. A receipt records quantities and unit cost; an issue uses current moving weighted average. Every movement stores quantity and unit cost as Decimal/Numeric and finalized value as integer paise, rounded half-up to the nearest paise. A transfer uses one atomic transaction and paired movements with the outbound value carried into the destination. Negative stock is rejected. SQLAlchemy guards and a SQLite trigger reject edits/deletes; corrections require compensating movements.

Backdated movements earlier than the latest movement date for an item and warehouse are rejected pending deterministic recalculation support. No implicit unit conversions, FIFO or LIFO are implemented. Zero stock has zero value and average cost. Purchase returns must reference a purchase receipt; sales returns must reference a sales issue and reuse its recorded unit cost. The present API foundation exposes movement issue/receipt endpoints; sales invoice intake is not represented by the current product, and issues therefore require explicit fulfillment confirmation.

## Invoice and accounting integration

Mapping is company scoped and gated on an existing reviewed processing job. Mapping does not post a receipt. Human confirmation and a separate receipt action are required. GST values and ITC decisions are untouched. Inventory services do not approve vouchers or create journals. The current invoice-specific voucher uniqueness and workflow are not a safe generic inventory-event representation, so `InventoryAccountingProposal` is a non-posting boundary pending integration through a compatible existing approval workflow. No duplicate voucher is created.

## Reports and operations

Authenticated endpoints provide items, categories, units, warehouses, receipts, issues, returns, transfers, approved opening balances, adjustment requests/approval, movement ledger, weighted-average stock summary/valuation, low stock and posted inventory asset account reconciliation. Low-stock items are scanned by the existing M19 company monitor and emitted as idempotent operational work. Reconciliation is informational and never inserts adjustments.

## Security and endpoints

All reads and writes resolve the active authenticated tenant. Item account/unit lookups validate company ownership. Mutations require OWNER or ACCOUNTANT. API paths are under `/api/v1/inventory`: `/categories`, `/units`, `/warehouses`, `/items`, `/movements/receipts`, `/movements/issues`, `/movements/transfers`, `/summary`, `/ledger`, and `/invoice-lines/{line_id}/mapping`.

## Limitations

This is an initial stock subledger foundation, not a complete perpetual-inventory accounting suite. SQLite has no verified multi-worker serialization guarantee for simultaneous stock admissions; PostgreSQL behavior is unverified in this environment. Inventory financial-intelligence findings for unusual adjustments, negative stock attempts and mapping gaps are not yet emitted. Adjustment approval has no frontend screen and currently does not generate an accounting proposal. Inventory accounting proposals are not linked to the existing invoice voucher approval workflow. No automated migration of existing invoices occurs.
