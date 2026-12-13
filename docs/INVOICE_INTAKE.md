# Invoice Document Intake

Milestone 3 implements authenticated invoice-source document storage and management. It does not read invoice contents for accounting purposes. OCR, extraction, classification, approval, GST reconciliation, voucher generation, and journal posting are not implemented.

## API

All routes are under `/api/v1/documents` and require a Bearer JWT plus an active company membership. The optional `X-Company-ID` header selects one of the caller's active company memberships; omitting it uses the existing tenant resolver's first active membership.

| Method and path | Behavior |
| --- | --- |
| `POST /api/v1/documents` | Multipart form field `file`; returns `201` and safe document metadata. |
| `GET /api/v1/documents?limit=50&offset=0` | Lists documents for the selected company only. |
| `GET /api/v1/documents/{document_id}` | Returns tenant-scoped metadata; another company's document appears as `404`. |
| `GET /api/v1/documents/{document_id}/download` | Audits access and streams the original as an attachment. |

An exact same-company SHA-256 duplicate returns `409` with the existing document ID. The check is company-scoped, and the database uniqueness constraint remains the concurrency backstop. Identical bytes in a different company are independent documents. A different hash does not imply that invoice contents are unique.

## Validation and storage

The API accepts PDF, PNG, JPG, and JPEG. It requires extension, declared MIME type, and file signatures to agree; it rejects empty, incomplete, and unsupported content. The default maximum is 10 MiB, configured by `MAX_UPLOAD_FILE_SIZE_BYTES` (1 byte to 100 MiB). Uploads are copied and hashed in 64 KiB chunks to a staging file, then atomically published under a generated name. The original basename is retained as display metadata. Client paths are never used.

`UPLOAD_DIR` selects the local storage root. The default `./uploads` is relative to the backend process working directory and is outside `frontend/public` and the production frontend bundle. Objects are organized as `<company-id>/<generated-id>.<extension>`. Database responses never expose storage keys. Download resolution rejects traversal, cross-company keys, and paths outside the configured root. Do not expose the upload directory through a static web server. Local storage uses a small service boundary so a future object-store implementation can replace it without changing the API contract; no cloud integration is included.

On a database error after file publication, the request removes the newly published file and rolls back document and audit rows. Duplicate rejection is audited in the requesting company. Successful downloads add a `DOCUMENT_ACCESSED` audit event. The existing append-only audit protections remain in force.

## Lifecycle and isolation

New records remain `UPLOADED`. There is no status-transition API because no OCR or processing worker exists. The model's existing `PARSED`, `EXTRACTED`, and `FAILED` values are not asserted by this workflow. No document is marked as processed merely because it was uploaded.

Every list, metadata, and download operation filters on the resolved tenant. Storage also requires the stored key to be directly under the same tenant directory. JWT authentication and membership checks reuse the existing dependencies. Uploader ID, company ID, server timestamp, byte size, media type, and SHA-256 are recorded. Original bytes are preserved.

## Local setup

From `backend/`, configure `UPLOAD_DIR` and `MAX_UPLOAD_FILE_SIZE_BYTES` in the local environment, apply the existing Alembic migrations, then start the API. From `frontend/`, set optional `VITE_API_BASE_URL` when deploying behind a non-default API prefix. Vite proxies `/api` to `http://127.0.0.1:8000` by default; use `VITE_API_PROXY_TARGET` to point local development at another backend URL.

The React screen signs in through the existing auth API, keeps its Bearer token in session storage, selects among returned company memberships, uploads with progress, lists/searches records, and downloads a file into an image/PDF preview pane. The backend is authoritative for file size, content, MIME, hash, and tenant checks; browser validation is only early feedback.

## Verification and limitations

Backend document tests use the existing disposable SQLite test fixture and temporary upload roots. They cover the PDF/PNG/JPEG paths, invalid extension/content/MIME, empty and oversized files, SHA-256, duplicate scope, database uniqueness, tenant access, download headers and audit, traversal rejection, and rollback cleanup. Frontend verification is the TypeScript production build; browser interaction still needs a configured API and an authenticated test company. No external AI key is required.

PostgreSQL runtime verification remains a release requirement. Existing local SQLite accounting databases are not used by the tests and must not be migrated as part of document intake work.
