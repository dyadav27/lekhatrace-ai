# Invoice Dataset Evaluation — Milestone 7

## Dataset inventory

The local source is `D:\wildcatter\Batch 1`. It contains 100 one-page PDFs in `invoices/` and one `batch_1.csv` with 100 rows. Each row has `filename`, `json_data`, and `ocred_text`; the JSON annotation is embedded in the CSV rather than stored in a separate JSON file. All 100 annotation JSON values parsed and paired with a PDF. No separate extracted-text files were present.

The PDFs opened successfully and each had searchable digital text. There were no scanned-only PDFs, duplicate PDF SHA-256 hashes, or corrupt PDFs in the inspected set. PDF sizes ranged from 3,050 to 4,061 bytes (357,781 bytes total). The CSV’s OCR text column is present but is not used as the extractor input. The inventory manifest records relative names, type, size, SHA-256, paired annotation reference, and evaluation usability in [INVOICE_DATASET_INVENTORY.csv](INVOICE_DATASET_INVENTORY.csv).

The annotations include invoice number/date; seller and client names, addresses and tax identifiers; 455 line items with description, quantity, unit, net price/net worth/gross worth and VAT percentage; and summary net/gross values and VAT fields. Currency is not a dedicated field; an `INR` prefix appears in the annotated gross total strings. The tax labels are VAT-oriented, and buyer `tax_id` is not explicitly a GSTIN. The dataset is therefore not treated as validated Indian GST evidence.

No README, licence, or usage restriction file was found under the dataset root. The source files were evaluated in place and no demo copies were made; redistribution rights are unclear.

## Method

`scripts/evaluate_invoice_dataset.py` reads the CSV/PDFs and calls the existing `extract_pages()` and `deterministic_extract()` functions. It deliberately does not call `extract_invoice_fields()` because that path may call Gemini depending on configuration. No provider/network calls are made. The source dataset, application databases, and uploaded documents are read-only for this evaluation.

All 100 PDFs are paired and usable. A filename-suffix split assigns suffixes divisible by five to development (20 files) and the remaining suffixes to held-out (80 files). This is deterministic, but the dataset has no template/category labels with which to stratify; filename order may correlate with document templates. The held-out result is the baseline and no parser tuning was performed against it. Run it with:

```powershell
backend\.venv\Scripts\python.exe scripts\evaluate_invoice_dataset.py --split heldout
```

The machine-readable aggregate report is [INVOICE_DATASET_EVALUATION_RESULTS.json](INVOICE_DATASET_EVALUATION_RESULTS.json). It intentionally does not store source/target field values. String normalization applies Unicode normalization, case folding, punctuation removal and whitespace collapse; date normalization accepts common numeric date layouts; financial parsing/comparisons use `Decimal`, never float. Exact match compares original trimmed values. Monetary error is reported only when both prediction and annotation parse to a Decimal.

For field mapping, `net_worth` is used as the taxable-amount proxy and `total_gross_worth` as the invoice-total target. Those annotation names are not a formal accounting schema, so these are dataset-label proxies. VAT total is compared to the sum of any extracted GST tax components only as a coarse tax-amount proxy; it is not evidence of matching tax treatment. The buyer tax identifier and individual tax component amounts are not scored because the annotations do not unambiguously map them to GSTIN/CGST/SGST/IGST/cess. Unit price, quantity, description and line net worth are compared by row position; there is no robust line-item alignment annotation.

## Held-out baseline

| Measure | Result |
| --- | ---: |
| PDFs / valid paired annotations | 100 / 100 |
| Held-out documents | 80 |
| Held-out PDF text extraction failures | 0 / 80 |
| Held-out structured extraction failures | 0 / 80 |
| Mean processing time | 0.0072 s/document |
| Median processing time | 0.0072 s/document |
| Complete-field exact accuracy | 0 / 80 (0%) |
| Complete-field normalized accuracy | 0 / 80 (0%) |
| Line-count exact accuracy | 10 / 80 invoices (12.5%) |
| Line-item field normalized accuracy | 0 / 1,068 annotated comparisons (0%) |

| Field (annotation target) | Exact | Normalized | Notes |
| --- | ---: | ---: | --- |
| Invoice number | 80/80 (100%) | 80/80 (100%) | |
| Supplier name | 80/80 (100%) | 80/80 (100%) | |
| Supplier tax identifier (`seller.gstin`) | 80/80 (100%) | 80/80 (100%) | Dataset label match only; not independent identifier validity verification |
| Invoice date | 0/80 (0%) | 0/80 (0%) | |
| Buyer name | 0/80 (0%) | 0/80 (0%) | |
| Currency | 0/80 (0%) | 0/80 (0%) | INR appears in the annotated total, but the extractor did not return a matching value |
| Taxable amount proxy (`summary.net_worth`) | 0/80 (0%) | 0/80 (0%) | No comparable prediction; MAE unavailable |
| Invoice total proxy (`summary.total_gross_worth`) | 0/80 (0%) | 0/80 (0%) | No comparable prediction; MAE unavailable |
| VAT total proxy | 0/80 (0%) | 0/80 (0%) | No comparable prediction; no GST treatment equivalence asserted |
| Buyer tax identifier / individual tax components | Not evaluated | Not evaluated | Ground-truth semantics do not map unambiguously to buyer GSTIN or GST components |

Successful example (aggregate, anonymized): invoice number, supplier name and supplier tax identifier matched all 80 held-out annotations exactly. Failed examples (aggregate, anonymized): invoice date and buyer name matched none of 80; no comparable amount predictions were produced; line-level field comparisons matched none of 1,068. No invoice values are reproduced here.

## OCR versus structured extraction

The application selected `pymupdf-text` for all 80 held-out PDFs. No Tesseract OCR was exercised, because the source PDFs already contain searchable text. The zero PDF/text extraction failures only measure opening and reading this digital-text sample; they do **not** measure OCR accuracy, scanned-image performance, layout robustness, or Tesseract resource behavior. Structured-field scores are downstream parser results on PyMuPDF text.

## Main weaknesses and next improvements

1. The existing rule parser does not recognize the dataset’s date and buyer-name layouts, and its total/tax labels do not align with this annotation vocabulary.
2. Line-table recognition is intentionally narrow; only 10/80 held-out invoice line counts matched, and none of the compared line fields matched by position.
3. A schema-aware evaluation adapter and explicit annotation mapping are needed before treating these VAT-labelled totals as relevant GST/accounting measurements.
4. Build a separate approved, representative scanned-PDF set to measure Tesseract CER/WER and downstream field extraction; retain a separate Indian GST evaluation set with reviewed truth.

No extraction implementation was modified before or after this baseline in this milestone.
