# Milestone 8 — Baseline Error Diagnosis

This diagnosis was completed before extraction changes. It uses the 20-document development split and inspects the first five files in deterministic filename order. Invoice values and identities are intentionally omitted.

## Five representative development invoices

| Sample | Pages / extracted text chars | Annotated items | Parser rows | Date, buyer, amount fields in PDF text | Description strings in PDF text |
| --- | ---: | ---: | ---: | --- | --- |
| Dev A | 1 / 1,007 | 6 | 3 | Date, buyer, taxable proxy and total all present | 6/6 |
| Dev B | 1 / 819 | 4 | 1 | Date, buyer, taxable proxy and total all present | 4/4 |
| Dev C | 1 / 1,172 | 8 | 1 | Date, buyer, taxable proxy and total all present | 8/8 |
| Dev D | 1 / 1,166 | 8 | 3 | Date, buyer, taxable proxy and total all present | 8/8 |
| Dev E | 1 / 1,156 | 8 | 2 | Date, buyer, taxable proxy and total all present | 8/8 |

The annotations and source text were compared locally. Only presence/equality counts are reported; no invoice text or field values were copied into this report.

## Failure classification

| Field | Development sample evidence | Classification |
| --- | --- | --- |
| Invoice date | All five annotated dates were present in PDF text in a parseable date form; the deterministic field was absent in all five. | **Field not extracted.** The parser requires a small set of date labels (`invoice date`, `date of invoice`, `dated`) that did not match these source layouts. This is not a normalization-only mismatch. |
| Buyer name | All five annotated buyer names appeared in source text; `buyer_name` was absent in all five. | **Field not extracted.** The buyer label/layout is not handled by the current rule pattern. The client-to-buyer annotation mapping itself is plausible, but only validated on these examples. |
| Currency | `INR` appeared in source text and the parser returned `INR` on all five samples. The Milestone 7 evaluator compared it to `summary.total_gross_worth` (a full amount string), producing five mismatches. | **Ground-truth mapping mismatch.** The 0/80 currency score in the preserved baseline is invalid as a currency-accuracy measurement. No baseline result file was changed. |
| Taxable amount | The annotated `summary.net_worth` value appeared in all five source texts, but no `taxable_value` was emitted. | **Field not extracted**, with an **unsupported/ambiguous annotation mapping** caveat: `net_worth` is not a formal declaration that this is the accounting taxable base. Parser rules only recognize a limited list of labels. |
| Invoice total | The annotated `summary.total_gross_worth` value appeared in all five source texts, but no `grand_total` was emitted. | **Field not extracted.** The total label/layout is not recognized by current deterministic amount rules. The annotation key is a reasonable total proxy but is not an independently reviewed accounting schema. |
| Tax amount/treatment | The annotation is VAT-oriented; the application extraction schema is split into GST fields. | **Unsupported/ambiguous annotation.** Do not map VAT to CGST/SGST/IGST or infer Indian GST treatment from a percentage. |
| Line items | All 34 descriptions in the five sample annotations appeared in PDF text, but the parser emitted only 10 rows total. Predicted row counts were 3, 1, 1, 3, and 2. | **Incorrect line-item structure.** The parser accepts a narrow numeric-row shape and misses most source table rows; positional comparison is also fragile without line matching IDs. |
| Buyer tax identifier | Annotation provides `client.tax_id` but does not declare that it is a GSTIN or specify its identifier scheme. | **Unsupported/ambiguous annotation.** Exclude from buyer-GSTIN scoring; do not relabel it. |

The five samples show missing rule extraction rather than unsupported source text for dates, buyer names and amount strings. The currency result is a concrete benchmark mapping defect. The held-out report remains byte-for-byte untouched in this diagnosis step; do not interpret its currency 0/80 value as evidence that the extractor missed currency.

## Consequence for Milestone 8

An extraction improvement should preserve the source-present values and evidence, but it must not train or tune against the held-out split. Before claiming any metric lift, correct the evaluation adapter in a new, versioned evaluation report and document the annotation semantics. This milestone's original `INVOICE_DATASET_EVALUATION_RESULTS.json` is preserved as the Milestone 7 baseline.
