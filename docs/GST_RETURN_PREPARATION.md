# GST Return Preparation

## Architecture and data reused

Return preparation extends the existing modular monolith. It reuses company-scoped invoices and line items, invoice field evidence, the GSTR-2B imports and reconciliation outcomes, human ITC decisions, membership roles, audit logs, and the existing GST reconciliation workspace. It does not create a second invoice, ledger, ITC, or audit system.

`GstRegistration` supports more than one GSTIN for a company. Migration 0015 seeds each existing company's current GSTIN as its initial registration; the legacy `Company.gstin` field remains for compatibility. `GstReturnPreparation` stores immutable-by-version calculation snapshots and `GstReturnReviewDecision` records human workflow events. Monthly periods use `YYYYMM`; financial years use an April-to-March label.

## Included preparation data

GSTR-1 currently includes reviewed or approved invoice records whose supplier GSTIN equals the selected company registration GSTIN. This excludes ordinary purchase invoices where the company is the buyer. Source values are retained with invoice, line, evidence, and document identifiers. B2B is assigned only when a valid recipient GSTIN exists. Missing recipient GSTIN or place of supply remains `REVIEW_REQUIRED`; the engine does not assume B2C or infer place of supply from addresses.

Supported positive/negative document handling is limited to invoices, debit notes, and credit notes that the source explicitly labels. Credit note values are represented with a negative sign and flagged because the current invoice model does not link the original invoice; debit notes retain the source sign. Only B2B classification is currently emitted as a supported supply category. Exports, SEZ, B2C, advances, amendments, nil-rated, exempt, and non-GST classifications are not inferred or fabricated; unsupported document/category data is flagged for review. Classification/source corrections must be made through the existing invoice review workflow and a controlled return revision; return-specific category overrides are not currently supported. Source GST components are summed independently using `Decimal` and two-decimal `ROUND_HALF_UP` display quantization. The preparation does not recalculate a statutory rate from taxable value.

## GSTR-3B and ITC boundaries

GSTR-3B preparation links available outward GSTR-1 data with purchase tax records recognized by invoice date and ITC reconciliation records by their selected GSTR-2B period. It separates purchase tax recorded in books, GSTR-2B tax, matched/mismatched records, human-approved eligible ITC, pending decisions, and differences. ITC is included component-by-component only when a human-approved eligible amount equals the source invoice tax components. Partial eligibility remains review-required because the existing decision model stores one total eligible amount without component allocation. ITC reversals are unknown (`null`), not assumed to be zero. Net tax liability is not calculated because statutory set-off order, reversals, reverse charge, payment offsets, and a complete sales/purchase population are not represented. Interest, late fee, and other liability adjustments are not prepared.

GSTR-2B presence or matching does not establish legal ITC eligibility. Human ITC decisions remain separate and unchanged. The current source model does not prove that all purchases or sales for a period are represented. Empty source populations are marked for review and are not presented as authoritative zeroes. The GSTR-3B outward liability and ITC cannot yet be reconciled to complete posted sales/purchase ledgers; the summary exposes this limitation.

## Validation categories and rules

Rule identifiers are versioned under `gst-preparation-1.0`. Implemented checks are data-quality/accounting consistency checks: unsupported document types, missing recipient GSTIN/place of supply/field evidence/line items/HSN-SAC, invalid GSTIN, conflicting IGST and CGST/SGST, state-vs-tax-component inconsistency, missing GSTR-2B links, non-clean reconciliation, pending ITC approval, absent partial component allocation, and unverified source populations. They are not a comprehensive set of statutory GST validation rules and are not a legal compliance certification.

Blocking `ERROR` issues cannot be acknowledged; correct source data and create a controlled new version. An authorized reviewer can acknowledge `REVIEW_REQUIRED` findings with a comment. Acknowledgement is auditable and does not assert legal eligibility. Unknown values are represented as `null`, distinct from a calculated zero.

## Snapshot, versioning, and review

Each preparation records the ruleset, calculation timestamp, deterministic source hash, detailed source snapshots, computed summaries, and validation findings. Repeating preparation with unchanged sources is idempotent. Changed source data makes the prior version stale. Recalculation requires the explicit controlled-revision flag; an unapproved previous version is marked superseded with history, while an approved/locked version remains intact. Return periods and calculations are company- and GST-registration-scoped.

Only OWNER, ACCOUNTANT, and CA_REVIEWER roles can create registrations/preparations, acknowledge review items, submit, approve, or lock. A clean snapshot moves through READY_FOR_REVIEW, REVIEWED, APPROVED, and LOCKED. Submission/approval requires the current source hash, and the person submitting for review cannot approve that same version. Approval is internal review only. No filing, portal submission, acknowledgement generation, or filed status exists.

## APIs and Copilot

Authenticated endpoints under `/api/v1/gst-returns` manage registrations, list/create preparations, return details/history, validation acknowledgement, and workflow transitions. Client-supplied totals are not accepted. Read-only Copilot registry tools return saved company-scoped GSTR-1/GSTR-3B summaries, preparation status, issues, and review history. Copilot cannot calculate authoritative values, change findings, approve, or file returns.

## Limitations

- Company legacy GSTIN remains unique for backward compatibility; additional registrations are maintained in the new registration table.
- Outward sales records are only usable when represented as reviewed invoices with the company's GSTIN as supplier. There is no dedicated sales register, customer registry, full posted sales ledger mapping, or statutory supply classification model yet.
- Place-of-supply determination is not inferred from addresses; multi-place supply and special jurisdiction rules require human work outside this initial engine.
- B2C subcategories, exports, SEZ, nil/exempt/non-GST supplies, advances, amendments, HSN-specific statutory thresholds, reverse charge liability, tax-payment offsets, and statutory return schema/export are unsupported.
- GSTR-2B import matching and existing ITC decisions are reused, but legal eligibility and complete purchase-population reconciliation are not established.
- PostgreSQL locking behavior and authenticated browser flows require separate runtime verification. SQLite migration and service tests do not prove PostgreSQL concurrency.

No GST portal filing capability or comprehensive statutory compliance claim is made.
