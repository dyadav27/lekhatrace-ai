# AI-Assisted Invoice Understanding

## What runs

Invoice processing first extracts page text and OCR words using the existing local PyMuPDF/Tesseract path. `AI_MODE=demo` is the default and uses the existing deterministic rules only. With explicit Gemini configuration, the same extraction service may request schema-constrained field and line-item proposals from Google Gemini. The response uses Pydantic models with strict string/integer types and per-field page/quote references.

Gemini is **not** an accounting decision maker. Proposed values are source-checked, marked as requiring human verification, and remain in the existing review workflow. There is no AI path to mark an invoice reviewed, approve a voucher, or post a journal. Existing deterministic accounting and voucher calculations remain authoritative.

## Text and vision modes

- `GEMINI_INPUT_MODE=text` sends extracted invoice text to Gemini. It is text-only LLM extraction, even when the source file is a PDF or image.
- `GEMINI_INPUT_MODE=vision` renders up to `GEMINI_MAX_VISION_PAGES` PDF pages in memory (or supplies the uploaded JPEG/PNG bytes) and sends those page images together with extracted text to Gemini. This code path genuinely supports multimodal/vision input through the Google GenAI SDK. The implementation has not been live-provider verified in this milestone.
- Local PDF text extraction and Tesseract OCR remain independent of the provider. Scanned-document OCR accuracy was not measured by Milestone 7.

Vision rendering obeys the PDF page and configured image-dimension limits and is bounded by a default five-page image cap. The extracted text for all pages is still sent; page images beyond that cap are not. It does not persist temporary rendered page files.

## Enablement and privacy

Default local configuration remains provider-free:

```dotenv
AI_MODE=demo
GEMINI_API_KEY=
GEMINI_MODEL=gemini-2.5-flash
GEMINI_INPUT_MODE=text
GEMINI_MAX_VISION_PAGES=5
```

To explicitly enable external processing, configure a valid secret `GEMINI_API_KEY`, set `AI_MODE=gemini` (or `auto` with a key), select `GEMINI_INPUT_MODE=text` or `vision`, and restart the backend. Never put a real key in source control. Text mode sends extracted invoice text to Google; vision mode sends extracted text and rendered/uploaded page images. The upload configuration endpoint reports whether external processing is enabled and the selected input mode, without returning the key.

Do not enable Gemini for the Kaggle `Batch 1` dataset under this milestone. No dataset invoice, annotation, or text was sent to a provider during implementation or testing. Organizations must approve provider terms, data handling, retention, residency and customer disclosure before enabling it for business documents.

## Evidence and review safeguards

- A provider value is accepted only with an evidence quote and a 1-based page number that exists in the extracted pages.
- The quote must occur in that page's extracted text, and the proposed value must be supported by the quote. Numeric values use `Decimal` parsing; no float arithmetic is used.
- Missing, malformed, unsupported or out-of-range evidence is rejected. Rejected proposals do not replace deterministic values; if none exist, the field remains missing.
- The provider is not asked for confidence. Accepted AI proposals use a neutral zero confidence score rather than trusting or fabricating model confidence. Their provenance is `gemini-text` or `gemini-vision` and `human_verification_required` stays true.
- AI-proposed generic `tax_category`, `tax_rate` and `tax_amount` remain generic. A generic VAT rate/amount is never mapped to CGST, SGST or IGST automatically.
- Existing GSTIN format/check-digit checks and deterministic header/line total reconciliation warnings remain in effect. Duplicate invoice identity is still enforced by the existing invoice identity/storage workflow, not by a model.
- Human edits continue through the audited correction endpoint. Only the user's explicit review action changes the invoice review state.

## Provider failure and fallback

Invalid JSON, strict schema/type errors, provider exceptions, and timeouts are caught by the existing processing job boundary. The job retains the deterministic extraction, records a sanitized warning such as `AI_PROVIDER_FALLBACK`, and remains in `NEEDS_REVIEW`. If configured vision rendering fails, the job retains deterministic extraction and records `AI_VISION_INPUT_FALLBACK`; it does not silently switch to another external request. Provider provenance is recorded in the job/extraction metadata when a Gemini proposal run occurs.

## Known limitations

- Gemini has not been tested against a live account, and no provider accuracy, latency, privacy, or compliance claim is made.
- Evidence verification is textual: it does not establish that a cited number belongs to the intended column or accounting concept. Human review remains mandatory.
- Provider output includes extracted text from all pages and, in vision mode, at most the configured image-page subset; later page layout may not be visible to the model.
- Line-item relationships and tax semantics remain layout-dependent. Generic tax values are retained separately from Indian GST-specific fields.
- The Milestone 7 report's currency metric compared `INR` to a full annotated amount; Milestone 8 diagnosed that mapping issue but intentionally preserved the baseline JSON. Do not use that baseline currency score as a valid currency metric.
- The Kaggle invoices are engineering/VAT-style documents with unclear redistribution terms and are not a reviewed Indian GST benchmark.

## Future evaluation

Only use a dataset whose usage and provider-processing rights have been explicitly approved. Keep development and held-out documents disjoint; correct and version the annotation mapping before measuring. Mock provider responses in ordinary tests. For any controlled live evaluation, use a small approved set, explicit provider opt-in, no production customer data, and a separate report that identifies model/version, input mode, pages sent, failures, latency, exact/normalized metrics, evidence-rejection rate and reviewer corrections. Never overwrite the preserved Milestone 7 baseline.
