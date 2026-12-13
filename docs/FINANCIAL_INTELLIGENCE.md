# Financial Intelligence and Exception Review

## Authority and scope

The service reads company-owned reviewed invoices and line items, persisted invoice-line classifications, vouchers, posted journal entries through reconciliation candidates, and imported bank transactions. Invoice extraction and ledger classification recommendations are proposals; a reviewed invoice is a human-reviewed source record; a voucher is proposed/approved accounting data; only `POSTED` journal entries represent posted ledger events. Bank reconciliation decisions remain controlled by the existing banking workflow.

Financial intelligence is deterministic-first and read-only against accounting sources. It records a potential exception for human review; a finding is not proof of an error or fraud. Scans do not change invoice values, GST/ITC treatment, classifications, vouchers, reconciliation decisions, payment state, or journals. The application currently has no voucher-posting endpoint, so approval-to-posting delay is not treated as an exception.

## Initial rules

| Rule | Trigger | Severity |
| --- | --- | --- |
| `bank.unmatched` v1.0 | Imported transaction is unmatched, needs investigation, or flagged as a duplicate candidate; severity is low until 30 days old, then medium. | LOW / MEDIUM |
| `bank.duplicate_candidate` v1.0 | Existing import logic identified a repeated reference or same date, amount, and description without a unique reference. The finding is explicitly a candidate, never a confirmed duplicate. Repeated amounts alone do not qualify. | MEDIUM |
| `bank.multiple_reconciliation_candidates` v1.0 | More than one proposed posted-journal candidate remains for one bank transaction. | MEDIUM |
| `bank.reconciliation_support_changed` v1.0 | Existing reconciliation state is `REVIEW_REQUIRED` because the banking workflow detected changed support for a prior confirmation. The finding does not reopen the reconciliation. | HIGH |
| `bank.unusual_amount` v1.0 | Amount is at least five times the median of at least ten earlier transactions for that same company bank account. This is a relative review signal, not a probability or error conclusion. | MEDIUM |
| `invoice.voucher_total_mismatch` v1.0 | Non-rejected voucher debit total differs from invoice payable (or total) by more than ₹0.02. | HIGH |
| `invoice.line_total_mismatch` v1.0 | Stored invoice line totals differ from invoice payable/total by more than ₹0.02. | MEDIUM |
| `invoice.duplicate_identity_candidate` v1.0 | Same normalized supplier identity and invoice number occur on multiple invoice records. This is a candidate requiring source-document comparison. | MEDIUM |
| `invoice.gst_arithmetic_mismatch` v1.0 | Taxable amount plus recorded Indian GST components, charges, discount, and round-off differs from invoice total by more than ₹0.02. It does not assess ITC eligibility. | MEDIUM |
| `invoice.classification_incomplete` v1.0 | A reviewed invoice has one or more lines without a human classification decision. | LOW |
| `classification.vendor_account_variance` v1.0 | Exact normalized description terms from the same vendor have different human-selected accounts. Legitimate treatment differences are explicitly acknowledged. | LOW |

An unusual-amount scan reports `INSUFFICIENT_HISTORY` until at least ten earlier transactions exist for a linked account. No universal rupee threshold is used.

## Finding lifecycle

The fingerprint is stable for rule identifier/version and the related source-record set. A scan updates the latest source snapshot, last-seen timestamp, and occurrence count. Unchanged resolved or dismissed findings stay closed. A changed source snapshot reactivates a closed finding as `OPEN` with a system history event. Rule errors are isolated, recorded in scan metadata, and do not clear findings from prior scans. Findings retain evidence snapshots with typed source pointers; source references have no foreign key so an investigation can display an unavailable-source state if a referenced record is later removed.

Human actions (`NOTE`, `ASSIGN`, `INVESTIGATE`, `RESOLVE`, `DISMISS`, and permitted `REOPEN`) append finding history and the existing append-only audit log in the same transaction. Assignment is validated against company membership. The backend never accepts a company ID from action payloads.

## API

All routes are below `/api/v1/financial-intelligence` and use the active authenticated company:

- `POST /scans`, `GET /scans`, `GET /scans/{scan_id}`
- `GET /findings` with status, severity, type, account, date, and pagination filters
- `GET /findings/{finding_id}`, `GET /findings/{finding_id}/history`
- `POST /findings/{finding_id}/actions`
- `POST /findings/{finding_id}/explanation`

Scanning and investigation actions require owner, accountant, or CA reviewer roles. AI explanation requests are limited to owner/CA reviewer and are an explicit action. They use the configured existing Gemini structured-output boundary only when Gemini mode and credentials are configured. The provider receives a bounded finding summary and evidence snapshots; returned record IDs must refer to existing related records. Invalid responses, unsupported IDs, missing configuration, and provider errors fall back to the deterministic rule text. AI cannot modify severity, status, records, or decisions. Tests mock the provider; no live provider calls are part of verification.

## Persistence and runtime limits

Alembic revision `0010_financial_intelligence` follows revision `0009_bank_statement_reconciliation`. New tables use company-scoped foreign keys for scan creators, finding assignees, evidence-to-finding links, and history actors. Evidence source IDs intentionally remain typed references without source foreign keys. A company-row `SELECT FOR UPDATE` is intended to serialize concurrent scans on PostgreSQL; SQLite ignores this lock. SQLite migration and API tests use disposable databases. PostgreSQL runtime behavior, scan concurrency/locking, and production-scale query performance have not been verified. Scans currently run synchronously in the API request; large ledgers may need a background job in a future, separately scoped milestone.
