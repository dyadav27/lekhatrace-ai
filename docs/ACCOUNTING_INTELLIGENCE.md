# Accounting intelligence and draft vouchers

This milestone adds a company-scoped workflow from a human-reviewed invoice to an approved purchase voucher draft. The workflow is deterministic and explainable. Approval does not create a journal entry or post to the ledger.

## Workflow

1. An invoice must have a processing job in `REVIEWED` state. The accounting API rejects invoices that have not completed invoice review.
2. The proposal endpoint matches the supplier against active vendors in the selected company, suggests expense accounts from existing company data, validates invoice/tax arithmetic, and returns warnings and evidence references.
3. An authorized owner, accountant, or CA reviewer confirms an existing vendor, chooses or accepts an account for every purchase line, and explicitly selects GST eligibility when GST is present.
4. Draft generation validates company ownership, active account types, invoice totals, GST treatment, payable availability, and exact debit/credit balance. A partial unique index on `(company_id, invoice_id)` prevents duplicate voucher drafts.
5. An owner or CA reviewer can approve or reject a proposed voucher. A decision row and append-only audit event are written in the same transaction. The voucher remains `APPROVED` or `REJECTED`; no journal row is created.

## Vendor matching

Matching checks an exact supplier GSTIN first, then a normalized exact legal/trade name, then conservative name similarity. The response includes `EXACT`, `PROBABLE`, or `UNRESOLVED`, confidence, candidate and an explanation. Similarity is only a suggestion: the frontend leaves the vendor unresolved until a user confirms an existing active vendor. Vendor records are never created as a side effect of matching. All searches are scoped to the active company.

## Account classification

Suggestions are limited to active `EXPENSE` accounts in the company chart. The service prefers a high-confidence approved vendor accounting rule, then a dominant account in that vendor's previously approved vouchers, then the vendor's configured default expense account, then conservative description/account token overlap. Every suggestion includes its confidence and reason. A missing or ambiguous suggestion requires the user to choose an existing expense account. The API rejects inactive, non-expense, or cross-company account identifiers and never creates accounts.

## GST validation and eligibility

All arithmetic uses `Decimal`; persisted money columns use the existing integer-paise storage type. The service compares invoice total to taxable value, GST, cess, charges, discount and round-off; checks line/header taxable and GST totals; and checks available place-of-supply information against the company state and tax split. Flagged GST source evidence and contradictory arithmetic or interstate/intrastate splits block draft generation until invoice data is corrected or verified.

When tax is present, a reviewer must choose `ELIGIBLE` or `INELIGIBLE`. Under eligible treatment, CGST/SGST/IGST are debited to existing active input-tax accounts (codes 1410, 1420 and 1430 with subtype `INPUT_TAX_CREDIT`). Under ineligible treatment, tax is included in purchase expense and is not represented as an input-tax asset. Cess ITC is not supported; if eligible treatment is selected with cess, generation is blocked because this chart currently has no configured cess input-credit account.

An exact supplier/invoice GSTR-2B record is compared separately. Missing or mismatching GSTR-2B data is returned as a reconciliation warning and does not suppress purchase recognition or draft generation. The workflow does not determine statutory ITC eligibility; that decision remains with the reviewer.

## Draft construction and evidence

Purchase lines debit the selected expense account. Eligible GST lines debit the existing input-tax assets; ineligible GST is expensed. Invoice charges, discounts, round-off and the gross payable are represented as balanced lines. The draft links to its source invoice and source invoice lines, and stores available page/source-text evidence for each originating line. The voucher response links back to the authenticated invoice processing/evidence screen.

The database enforces company-scoped foreign keys for voucher vendor, accounts, source invoice lines, invoice and approval membership. A unique company/invoice index makes repeated generation idempotent. Existing posted journal immutability and reversal protections remain separate and unchanged.

## API

- `GET /api/v1/accounting/documents/{document_id}/proposal` — company-scoped vendor, account and GST proposal for a reviewed invoice.
- `GET /api/v1/accounting/invoices/{invoice_id}/proposal` — same proposal by invoice ID.
- `POST /api/v1/accounting/invoices/{invoice_id}/draft` — authorized draft generation; accepts `vendor_id`, `account_mappings` keyed by source invoice line ID (or `invoice` for an invoice without line items), and `gst_treatment`.
- `GET /api/v1/accounting/vouchers` — tenant-scoped voucher list, optionally filtered by status.
- `GET /api/v1/accounting/vouchers/{voucher_id}` — tenant-scoped voucher details, lines, decision history and evidence references.
- `POST /api/v1/accounting/vouchers/{voucher_id}/decision` — owner/CA reviewer approval or rejection with optional comments.

Draft generation is available to owners, accountants and CA reviewers. Approvals and rejections are limited to owners and CA reviewers. Cross-company access returns not found or forbidden according to the endpoint's resource/role boundary.

## Frontend

The Accounting review workspace lists reviewed invoices, opens vendor matching and account classification, displays evidence references and the GST breakdown, allows an authorized user to choose existing records and tax treatment, previews voucher debit/credit totals, and offers approval or rejection. The interface communicates that approval does not post to the ledger. Authorization remains enforced by the backend.

## Not implemented

- Journal posting for approved vouchers, payment settlement, or reversal UI.
- Full GSTR-2B reconciliation, GST-return filing, or an automatic legal ITC determination.
- Creation or maintenance UI for vendors/chart accounts from this screen; manage these through the existing tenant-scoped vendor and account APIs.
- OCR/LLM-based vendor identity resolution or opaque learned account suggestions.
- Editing a voucher after it is generated. Correct the reviewed invoice and regenerate only through an explicitly designed amendment workflow; a current proposed voucher is idempotently returned on retries.
- PostgreSQL concurrency verification. Local development and the milestone's tests use SQLite.
