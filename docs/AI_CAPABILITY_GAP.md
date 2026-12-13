# LekhaTrace AI Capability Gap Assessment

This assessment is based on repository code and documentation, not vendor demonstrations or external API calls. Dataset evaluation results are in [INVOICE_DATASET_EVALUATION.md](INVOICE_DATASET_EVALUATION.md).

| RFP capability | Status | Repository evidence and boundary |
| --- | --- | --- |
| Vision/OCR and invoice-to-voucher | Partially implemented | `backend/app/services/invoice_processing.py` uses PyMuPDF text, Tesseract for image/scanned PDF pages, deterministic field rules, optional Gemini text or multimodal page-image proposals, strict structured output and page-quote checks. The provider logic is covered by mocked tests, but live Gemini and vision accuracy have not been runtime verified. Extraction remains human-reviewed. Accounting suggestions, balanced purchase voucher drafts and human approval exist in `backend/app/services/accounting_intelligence.py`; approval leaves the voucher draft and does not post a journal. The dataset verifies digital-text extraction only. |
| Autonomous GST, e-Invoice and TDS compliance | Partially implemented | GST arithmetic, warnings, reviewer-selected treatment and accounting validation exist. They are deterministic rules and human decisions. No autonomous statutory compliance, e-Invoice submission, TDS lifecycle or filing workflow was found. |
| Inventory and stock management | Not implemented | No inventory/stock domain models, APIs or screens were found in the application source. |
| WhatsApp and multilingual voice assistant | Not implemented | No WhatsApp integration, speech input/output, or multilingual voice workflow was found. |
| Multi-client CA audit and tax portal | Partially implemented | Company-scoped tenancy, switching/selection, evidence and audit trail support a foundation for multiple client companies. A CA-specific multi-client audit/tax portal and external tax integrations were not found. |
| Natural-language report and invoice builder | Not implemented | No natural-language reporting/query interface or invoice authoring workflow was found. |
| AI-generated extensions and autonomous coding | Not implemented | No code-generation or autonomous software-modification feature was found. Existing `agent_runs`/`agent_events` models are records, not proof of autonomous agents. |
| Offline-first and cloud synchronization | Not implemented | No offline persistence, sync queue, conflict resolution or cloud synchronization implementation was found. |

## Extraction implementation

- **Traditional OCR:** Tesseract is called for image files and PDF pages without sufficient embedded text. `extract_pages()` first uses the PDF text layer when available.
- **Deterministic parsing:** `deterministic_extract()` uses regexes, labels, and constrained line patterns. Confidence is heuristic and evidence is tied back to page text; it is not a calibrated probability.
- **LLM extraction:** `_gemini_proposals()` uses the Google GenAI SDK and a strict structured Pydantic response. `GEMINI_INPUT_MODE=text` sends extracted text; `vision` supplies rendered or uploaded page images plus text. Both modes are explicitly opt-in and gate proposals against verified page quotes. Provider behavior is mocked in tests only; this review made no external calls and sent no invoice data. See [AI-assisted invoice understanding](AI_INVOICE_UNDERSTANDING.md).
- **Other ML models:** No other ML inference implementation was identified in the reviewed extraction path.

Vendor matching, account suggestions, GST arithmetic, voucher balance checks, and approval are deterministic application logic with human review. They are not autonomous AI agents.

## Three highest-value next AI investments

1. **Evidence-grounded extraction quality:** improve header and line-item parsing with a reviewed Indian invoice corpus, explicit confidence calibration, field-level evidence, and human correction feedback. Keep rule-based validation and reviewer approval as guardrails; compare deterministic and optional model proposals offline before enabling any provider.
2. **GST exception explanation and compliance support:** build a versioned deterministic rules layer for invoice arithmetic, GST treatment flags and GSTR-2B mismatches, then use a constrained language model only to explain cited evidence/rule outcomes. Do not automate statutory filing or eligibility decisions without explicit approved rules and human sign-off.
3. **CA multi-client natural-language reporting:** add a tenant-scoped query/report layer over approved ledger and invoice facts, returning traceable filters, totals and source links. Restrict it to a query plan allowlist and permission checks; do not let model output execute arbitrary SQL or write accounting records.

## Verification limits

This capability assessment verifies repository implementation boundaries. It does not certify OCR accuracy across scanned layouts, Gemini accuracy/privacy/compliance, production provider readiness, statutory compliance, inventory, voice, offline sync, or external tax integrations. Those capabilities are either absent or require separate product, legal, security and runtime validation.
