# Invoice Dataset Evaluation — Corrected Baseline (Milestone 8.1)

This is a corrected annotation-mapping baseline. It is **not** a Milestone 8 accuracy improvement: it runs the unchanged deterministic extractor, without Gemini, and uses the existing 80-document held-out split. The original Milestone 7 results artifact remains preserved at `INVOICE_DATASET_EVALUATION_RESULTS.json`.

## Dataset and annotation audit

The local dataset contains 100 searchable, one-page PDFs and 100 paired CSV rows. Every `json_data` cell parsed, and every row paired with a PDF. Each row also has `ocred_text`; no standalone annotation or extracted-text files exist. The CSV annotations use these top-level fields:

- `invoice_no`, `date_of_issue`
- `seller` and `client` objects
- `items` array
- `summary` object

Relevant financial annotations are:

| Meaning | Annotation property | Use in corrected evaluation |
| --- | --- | --- |
| Header taxable/net amount | `summary.total_net_worth` | Compared with extracted `taxable_value` |
| Header gross total | `summary.total_gross_worth` | Compared with extracted `grand_total` |
| Header VAT total | `summary.total_vat` | Ground truth exists, but is not scored against GST components |
| VAT amount alias | `summary.vat_amount` | Recorded separately; not treated as GST |
| Line unit price | `items[].net_price` | Compared with extracted `unit_price` |
| Line net/taxable amount | `items[].net_worth` | Compared with extracted `taxable_value` |
| Line gross amount | `items[].gross_worth` | Compared with extracted `line_total` |
| Line description, quantity, unit | `items[].description`, `quantity`, `unit_measure` | Compared with corresponding extracted line fields |
| Line VAT rate | `items[].vat_pct` | Not evaluated as an Indian GST rate |

`summary` has no dedicated currency key. The corrected evaluator derives currency only from an explicit ISO currency prefix on `summary.total_gross_worth`; it compares the code separately from the amount. Extracted `Rs`/`Rs.` is normalized to `INR`, matching the dataset’s explicit `INR` annotation prefix. No amount string is compared to a currency code.

The annotation aliases are internally consistent across all 100 rows: item net sums match `summary.total_net_worth` (100/100), item gross sums match `summary.total_gross_worth` (100/100), and gross minus net matches both `summary.total_vat` and `summary.vat_amount` (100/100 for each). These consistency checks do not establish that the VAT represents Indian GST.

## Method

The evaluator calls `extract_pages()` and `deterministic_extract()` only. It does not call `extract_invoice_fields()` or any provider. No extractor rule was tuned against the held-out set. The deterministic split remains filename-suffix modulo five: 20 development documents and 80 held-out documents. The dataset has no template labels suitable for stratification, so filename ordering may correlate with layouts.

Financial normalization uses `Decimal`; it does not use binary floats. Text normalization applies Unicode NFKC, case folding and whitespace collapse while retaining punctuation. Dates accept the dataset’s supported unambiguous formats. Line-item matching is by row position because the annotations provide no stable match key shared with extractor rows; this limits interpretation when row structure differs.

Run the corrected baseline and write only the corrected result artifact with:

```powershell
backend\.venv\Scripts\python.exe scripts\evaluate_invoice_dataset.py --split heldout --output-dir docs
```

The resulting aggregate report is [INVOICE_DATASET_EVALUATION_CORRECTED_RESULTS.json](INVOICE_DATASET_EVALUATION_CORRECTED_RESULTS.json). It contains no invoice field values or source text.

## Held-out corrected baseline

| Measure | Result |
| --- | ---: |
| PDFs / valid paired annotation rows | 100 / 100 |
| Held-out documents | 80 |
| PDF text extraction failures | 0 / 80 |
| Structured extraction failures | 0 / 80 |
| Mean processing time | 0.0070 s/document |
| Median processing time | 0.0069 s/document |
| Complete comparable header fields, exact | 0 / 80 (0%) |
| Complete comparable header fields, normalized | 0 / 80 (0%) |
| Exact line counts | 10 / 80 invoices (12.5%) |
| Line-item field comparisons | 2,136; 0 exact or normalized (0%) |

| Evaluated field | Exact | Normalized | Missing predictions |
| --- | ---: | ---: | ---: |
| Invoice number (`invoice_no`) | 80/80 (100%) | 80/80 (100%) | 0 |
| Invoice date (`date_of_issue`) | 0/80 (0%) | 0/80 (0%) | 80 |
| Supplier name (`seller.name`) | 80/80 (100%) | 80/80 (100%) | 0 |
| Buyer name (`client.name`) | 0/80 (0%) | 0/80 (0%) | 80 |
| Supplier tax identifier (`seller.gstin`, literal identifier match only) | 80/80 (100%) | 80/80 (100%) | 0 |
| Currency (explicit prefix on `summary.total_gross_worth`) | 80/80 (100%) | 80/80 (100%) | 0 |
| Taxable amount (`summary.total_net_worth`) | 0/80 (0%) | 0/80 (0%) | 80 |
| Gross total (`summary.total_gross_worth`) | 0/80 (0%) | 0/80 (0%) | 80 |

For the amount fields, no predictions were available, so mean absolute error is not computable. The 356 held-out line annotations had 0/356 matches for each evaluated line field: description, quantity, unit, unit price, net/taxable amount and gross amount. The parser did emit some description and gross line values, but row-position comparisons did not match; it emitted no comparable quantity, unit, unit-price or taxable line values.

## What changed from Milestone 7

| Field/result | Milestone 7 report | Corrected report | Reason |
| --- | ---: | ---: | --- |
| Currency | 0/80 | 80/80 | Corrected mapping extracts the `INR` annotation prefix and equates the source’s `Rs` marker with INR. This is an evaluation mapping correction, not an extractor change. |
| Tax amount | 0/80 | Not evaluated | The former comparison treated VAT ground truth as comparable to a sum of GST-specific fields. That is not a valid mapping. |
| Taxable amount | 0/80 | 0/80 | Uses the explicit `summary.total_net_worth` property; no deterministic prediction exists in the held-out run. |
| Invoice total | 0/80 | 0/80 | Reported as gross total from `summary.total_gross_worth`; all predictions remain missing. |
| Line-item fields | 0/1,068 | 0/2,136 | Corrected mappings separately score line net amount and gross amount and include annotated unit. Denominator and field composition changed, so the two rates are not directly comparable. |
| Invoice number, supplier name, supplier identifier, date, buyer name, complete-field accuracy | Unchanged | Unchanged | Results remain 80/80 for the first three, 0/80 for date and buyer, and 0/80 complete-field accuracy. |

## Not evaluated

- `client.tax_id` is not assumed to be a GSTIN and is not subjected to Indian GSTIN validation.
- VAT amounts and rates are not mapped to CGST, SGST, IGST, cess or GST rates. The dataset does not provide separate Indian GST tax components.
- There is no independently annotated per-line VAT amount; deriving it from gross minus net would manufacture a target.
- Header discounts, round-off, freight and additional charges have no distinct ground-truth properties.
- Supplier identifier results are literal annotation matches only, not tax registration verification.
- OCR quality is not measured: all evaluated PDFs had digitally searchable text and the application used PyMuPDF text extraction.

The corrected report does not establish provider accuracy, OCR accuracy on scans, Indian GST correctness, or an improvement from Milestone 8. No original dataset file or Milestone 7 result artifact was changed.
