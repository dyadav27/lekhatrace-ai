# Invoice extraction and review

## Implemented workflow

An authorized company member uploads a PDF, JPEG, or PNG to private document storage. A processing request creates a tenant-scoped processing job and schedules work with FastAPI `BackgroundTasks`. Text-searchable PDF pages are read with PyMuPDF; scanned PDF pages are rendered and passed to Tesseract OCR. JPEG and PNG files are processed with Tesseract. The job stores page text and word-level normalized coordinates, extracted fields, validation findings, engine name, and a sanitized failure code. The review UI loads source pages through an authenticated company-scoped endpoint.

Deterministic rules propose invoice number and dates, supplier/buyer identifiers and selected address fields, GST values, common totals, and line items that match a constrained quantity/price/total pattern. Values that cannot be found are left empty. This is an early invoice workflow, not general-purpose OCR or a guarantee of correct accounting data. Line item recognition and Indian invoice layouts need broader evaluation with representative, approved samples.

The reviewer can correct header fields and line items, inspect evidence, save corrections, and mark the invoice reviewed. Corrections are recorded in review history and audit events. Reviewed invoice data is stored in invoice and line item entities using integer-paise-backed monetary fields. This milestone does not create vouchers, perform GST reconciliation, approve accounting classifications, or post journal entries.

Evidence boxes use `normalized_page_0_1`: `[x0, y0, x1, y1]` fractions of page width and height. An evidence score is a heuristic derived from source/OCR evidence; it is not a calibrated probability. Optional Gemini proposals require a verified page quote that supports the value. Text mode sends extracted text; vision mode sends page images and text. Accepted proposals remain subject to human review and deterministic validation. See [AI-assisted invoice understanding](AI_INVOICE_UNDERSTANDING.md) for enablement and privacy details.

## Local configuration

The relevant environment settings are:

| Setting | Purpose |
| --- | --- |
| `OCR_ENGINE` | `tesseract` (default) or `disabled`; disabling it makes scanned documents fail explicitly. |
| `TESSERACT_CMD` | Tesseract executable name or path. Install Tesseract and the required language data separately. |
| `INVOICE_PROCESSING_TIMEOUT_SECONDS` | Per OCR invocation and provider request timeout. |
| `MAX_PDF_PAGES` | Maximum PDF pages accepted by document processing. |
| `MAX_IMAGE_WIDTH`, `MAX_IMAGE_HEIGHT` | Upload-time image dimension limits. |
| `AI_MODE` | `demo` (default deterministic extraction), `auto` (Gemini only when a key is configured), or `gemini`. |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | Optional provider credentials and model. Never place real credentials in source control. |
| `UPLOAD_DIR` | Private document storage directory. |

The Python requirements do not install Tesseract. If it is missing, scanned files return a clear unavailable-engine error; text-searchable PDFs can still use the local text path. The provider integration has not been verified against a live Gemini account in this development workflow.

Example local verification, after normal project setup and applying migrations to the intended development database:

```powershell
cd backend
alembic upgrade head
pytest -q
```

For a safe manual workflow check, use a disposable development account/company and synthetic invoice with no real customer data: upload a text PDF and a scanned image, start processing, inspect the detected fields and source evidence, correct a value, and mark the invoice reviewed. Verify that the processing status, review history, invoice, line items, and audit events appear under that company. Do not use production invoices for development testing.

## Runtime and recovery limits

Processing rows are durable, but execution uses in-process FastAPI background tasks. A process restart can interrupt work; startup recovery marks queued/processing jobs failed and users can retry them. There is no durable broker, worker lease, distributed retry queue, or cross-worker processing lock in this milestone. Deploy one application worker until a later milestone adds and verifies multi-worker job coordination. OCR timeout is bounded per Tesseract invocation, not as a total multi-page job deadline, and Tesseract's memory use is not independently capped here.

The configured parser semaphores and SQLite behavior are process-local. They do not provide cross-process quota or parser admission guarantees. The PostgreSQL-specific concurrency behavior must be verified against a real PostgreSQL deployment before relying on multiple API workers.

## Deployment readiness

The repository does not currently define a Render blueprint, Dockerfile, or deployment-specific Tesseract image. A production image for scanned invoices must install Tesseract plus the needed trained language data and configure a valid `TESSERACT_CMD`. A deployment must also provide a durable private document store; an ephemeral container filesystem is not suitable for uploaded invoices. SQLite, if used for a single-instance deployment, also requires durable storage and backup procedures. Multi-instance production should use a separately provisioned PostgreSQL service and object storage, after their locking, migration, backup, retention, and restore behavior has been verified.

The current backend serves `frontend/dist` when it exists, so a single web service can build the frontend before starting Uvicorn. Alternatively, host the Vite output as a separate static site and set `VITE_API_BASE_URL` to the backend API URL; configure the backend's `CORS_ORIGINS` with that exact site origin. Vite's `VITE_API_PROXY_TARGET` is only a development-server proxy setting and is not a production API configuration. A representative single-service sequence is: install backend requirements, install frontend dependencies with `npm ci`, run `npm run build`, apply Alembic migrations as a separately controlled step, then start `uvicorn app.main:app --host 0.0.0.0 --port $PORT` from `backend/`. This describes required build steps, not an existing Render deployment configuration.

Before public deployment, configure a unique production `JWT_SECRET_KEY`, production `APP_ENV`, explicit `CORS_ORIGINS`, a durable database and storage path, upload/quota limits, monitoring and backup/restore procedures. Keep `AI_MODE=demo` unless the organization has approved sending invoice content to the external Gemini service and configured appropriate data handling controls. Do not claim provider privacy, compliance, or accuracy guarantees based solely on this application integration.

The application does not run migrations automatically at startup. Apply Alembic migrations as a controlled deployment step and back up the database first.
