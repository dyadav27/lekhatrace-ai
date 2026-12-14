# GSTR-2B reconciliation and human ITC review

Return-period preparation is documented in [GST Return Preparation](GST_RETURN_PREPARATION.md). It uses reconciliation results and human ITC decisions as evidence without treating GSTR-2B matching as legal ITC approval.

The implementation extends the existing `Gstr2bRecord` and `GstReconciliation` concepts. It does not create purchase invoices or vouchers from GSTR-2B rows. Company purchase invoices remain the accounting source, and posted journal reporting remains unchanged by reconciliation or ITC decisions.

## Supported import format

The current importer supports a documented UTF-8 CSV, up to 10 MiB and 5,000 data rows. Required headers are `supplier_gstin,supplier_name,invoice_number,invoice_date,taxable_value,cgst,sgst,igst`; `cess` is optional and defaults to zero. Invoice dates may be `YYYY-MM-DD`, `DD/MM/YYYY`, or `DD-MM-YYYY`. Amounts are plain rupee decimal strings with no more than two decimal places. The selected return period is supplied as `YYYYMM`.

This CSV is a controlled LekhaTrace import schema; it is not represented as an official GST portal export. Official GSTR-2B JSON variants are not parsed in this milestone. The source filename, SHA-256, importer, timestamp, selected period, original cell values, row errors and preview state are retained in a tenant-scoped import batch. The file itself is not written to public or shared storage. A byte-identical file is idempotent within a company and return period. A different period for the same company/hash is rejected.

Rows with invalid GSTIN, missing supplier/invoice details, invalid dates, negative or malformed amounts, excess precision, and duplicate keys are retained in preview with an explicit reason. Confirmation inserts only valid rows and records any duplicates discovered against previously confirmed records. Reconfirmation is idempotent.

## Matching and tolerance

Matching is deterministic and company-scoped. It first compares normalized supplier GSTIN and invoice number (uppercase, remove spaces and punctuation, preserve original stored strings). If no normalized invoice key matches, a candidate may be suggested only when supplier GSTIN matches, invoice date is within three days, and taxable value is within ₹1.00. Multiple candidates are marked ambiguous; duplicate source/book keys are marked possible duplicates and require human review.

For a proposed pair, supplier GSTIN, normalized invoice number, date, taxable value, CGST, SGST, IGST, and cess are compared independently. Monetary comparison tolerance is ₹0.01 (one paise), matching storage precision; candidate-generation tolerance is ₹1.00 and never determines an amount match. Differences above one paise produce value/tax mismatch statuses. Human match decisions and reasons are kept separately from deterministic status and are not overwritten by reruns.

For `MISSING_IN_GSTR2B`, the current model has no explicit book invoice-to-return assignment. The report uses invoice date month as a documented return-period proxy. Supplier filing periods can differ, so this exception is a review queue rather than proof of omission.

## ITC review boundary

ITC eligibility defaults to `PENDING_REVIEW`. An authorized human can record eligible, ineligible, partially eligible, or pending review with a reason. Partial amounts use paise precision and cannot exceed the purchase invoice's recorded CGST+SGST+IGST+cess. Decisions are append-audited with previous and new state. This workflow does not encode legal eligibility rules, file a return, claim ITC, update voucher treatment, or modify accounting entries. Cess is preserved and compared but there is no configured cess input-tax ledger account in the existing chart.

## API and migration

Company-authenticated APIs are under `/api/v1/gst-reconciliation`: import preview/history/confirmation, imported records, company-period purchase invoices, reconciliation runs/results, manual match decisions, ITC decisions, audit history, and ITC summaries. Mutations require OWNER, ACCOUNTANT, or CA_REVIEWER membership. IDs are always resolved within the authenticated company.

Revision `0011_gstr2b_import_and_itc_review` adds import batches, cess/source metadata, nullable invoice links for missing-in-books findings, idempotency and decision fields. It leaves existing invoice, voucher, accounting and journal rows intact. Legacy reconciliation rows remain intact and are marked as legacy-provenance in the new metadata; the migration does not convert historical decisions.
