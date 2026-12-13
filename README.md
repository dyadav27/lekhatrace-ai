# LekhaTrace AI

LekhaTrace AI is being developed as an evidence-linked accounting intelligence platform for Indian MSMEs and CA firms. The intended workflow connects invoice details and accounting suggestions to source documents, extracted-field evidence, confidence, review decisions, and an audit trail. This makes an accounting result reviewable back to its source instead of presenting OCR output without its supporting evidence.

The repository now supports a reviewed invoice workflow through deterministic accounting suggestions, balanced purchase voucher drafts, and human approval. See [Current implementation status](#current-implementation-status) for the boundary between working features and planned workflow stages.

## Technology stack

- **Backend:** Python 3.11 or newer, FastAPI, SQLAlchemy, Pydantic Settings, Alembic, and Uvicorn.
- **Database:** SQLite by default for local development; PostgreSQL support is configured through SQLAlchemy and psycopg.
- **Authentication:** JWT access tokens and bcrypt password hashing.
- **Frontend:** React, TypeScript, Vite, React Router, TanStack Query, Lucide, and Recharts.
- **Document and AI libraries:** PyMuPDF and Pillow support document reading; Google GenAI is an optional extraction provider. Scanned-document OCR calls the Tesseract executable configured by `OCR_ENGINE` and `TESSERACT_CMD`.

Dependency versions are pinned in `backend/requirements.txt`; JavaScript package versions and the npm lockfile are in `frontend/package.json` and `frontend/package-lock.json`.

## Repository structure

```text
.
├── backend/
│   ├── app/
│   │   ├── api/v1/       # Versioned FastAPI routes
│   │   ├── core/         # Settings, database, auth dependencies, errors
│   │   ├── models/       # SQLAlchemy entities
│   │   ├── schemas/      # Pydantic request and response models
│   │   └── services/    # Application services and demo seeding
│   ├── alembic/          # Database migrations
│   ├── data/             # Local development data area
│   ├── uploads/          # Local uploaded-document storage
│   ├── pyproject.toml
│   └── requirements.txt
├── frontend/              # React/Vite application
└── docs/                  # Architecture and workflow notes
```

The checkout may also contain local virtual environments, SQLite databases, uploaded documents, and build output. These are developer data or generated files, not source to commit.

## Prerequisites

- Python 3.11+ (the backend project declares `requires-python = ">=3.11"`).
- Node.js and npm compatible with the installed Vite version.
- Git.

PostgreSQL is optional for local development; SQLite is the configured default. No external AI key is required for deterministic demo mode.

## Backend setup

Run these commands from the repository root in Windows PowerShell:

```powershell
cd backend
if (!(Test-Path .venv)) { py -3.11 -m venv .venv }
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
if (!(Test-Path ..\.env)) { Copy-Item ..\.env.example ..\.env }
# Edit ..\.env locally if needed; do not commit it.
alembic upgrade head
uvicorn app.main:app --reload
```

The virtual environment can be created with the installed Python version if it is newer than 3.11. If PowerShell activation is unavailable, invoke `.venv\Scripts\python.exe` and `.venv\Scripts\uvicorn.exe` directly. On macOS/Linux, create the virtual environment only if it does not already exist (`test -d .venv || python3 -m venv .venv`), activate it with `source .venv/bin/activate`, install the same requirements file, and copy `.env.example` only when `.env` does not yet exist (`test -f .env || cp .env.example .env`). Then run the same Alembic and Uvicorn commands from `backend/`.

The provided `.env.example` documents the supported settings using placeholders and local defaults. `UPLOAD_DIR` controls private local invoice storage and `MAX_UPLOAD_FILE_SIZE_BYTES` defaults to 10 MiB. Keep `AI_MODE=demo` for deterministic local behavior without an external provider key. Use a unique secret for any non-demo deployment; production settings reject missing, short, or known placeholder JWT secrets.

## Frontend setup

In a second Windows PowerShell window from the repository root:

```powershell
cd frontend
npm ci
npm run dev
```

Open the local URL printed by Vite (normally `http://localhost:5173`). To build the frontend:

```powershell
npm run build
```

The equivalent commands work on macOS/Linux with the corresponding path separators. `npm ci` uses the checked-in `package-lock.json` for a reproducible install.

## Verification

With the backend running, request its health endpoint:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
```

The API health route is also available at `http://127.0.0.1:8000/api/v1/health`. Both report application and database connectivity. FastAPI’s interactive API description is at `http://127.0.0.1:8000/docs`.

The frontend is available at the Vite URL. A successful `npm run build` checks TypeScript compilation and creates the production bundle in `frontend/dist/`.

The initial backend migration is in `backend/alembic/versions/`; inspect available migration history from `backend/` with:

```powershell
alembic history
```

## Synthetic invoice workflow

For a disposable local development database, apply Alembic migrations, start FastAPI and Vite, sign in with a development account, select a company, and upload a synthetic PDF or image. Start processing from the invoice inbox, open the review workspace, inspect detected values and their page evidence, correct a field if needed, then save or mark the extraction reviewed. The application persists the job, extraction, review history, invoice, and audit events. Use synthetic documents only; local extracted page text and uploaded originals may contain sensitive data. For safe migrations and OCR prerequisites, see [Invoice extraction and review](docs/INVOICE_EXTRACTION.md).

After human invoice review, open **Accounting review** to resolve the vendor and expense account, assess GST eligibility, generate a balanced draft purchase voucher, and approve or reject it. Approval remains a draft state; journal posting is not part of this workflow. See [Accounting intelligence](docs/ACCOUNTING_INTELLIGENCE.md).

## Database and local data

The default database URL is `sqlite:///./lekhat_trace.db`, resolved relative to the backend process working directory. The default upload path is `./uploads`, also relative to that working directory and outside frontend public assets. Local checkout data may include additional SQLite files or upload directories; do not delete or replace them as part of setup.

Never commit local databases, uploaded invoices, environment files, or credentials. Invoice files can contain sensitive business and personal information. The root `.gitignore` excludes common local database and upload artifacts; review `git status` before sharing changes.

## Current implementation status

### Implemented in the repository

- FastAPI application setup, API v1 registration, and health checks.
- Login and current-user endpoints using JWT authentication.
- Company listing/creation with membership roles and tenant context.
- Vendor listing/creation.
- Chart-of-accounts listing/creation and demo account seeding.
- SQLAlchemy models and an initial Alembic migration for companies, vendors, invoices, document metadata, evidence, GST reconciliation, vouchers, approvals, journals, and audit/agent records.
- React/TypeScript invoice document workspace with login, company selection, upload progress, tenant-scoped listing, and authenticated page preview/download.
- Authenticated company-scoped document endpoints with bounded upload, PDF/PNG/JPEG signature checks, SHA-256 duplicate protection, private local storage, and upload/access audit records.
- See [Invoice intake and document management](docs/INVOICE_INTAKE.md) for API, storage, validation, and lifecycle details.
- PDF text extraction and Tesseract OCR for scanned PDFs/images, conservative invoice field extraction, source evidence, validation, and a human review workflow. See [Invoice extraction and review](docs/INVOICE_EXTRACTION.md) for setup, limitations, and deployment requirements.
- Deterministic vendor matching and expense-account suggestions, tenant-scoped accounting proposal/draft/decision APIs, balanced idempotent purchase vouchers, voucher-to-invoice-line evidence links, and audited approve/reject decisions. See [Accounting intelligence](docs/ACCOUNTING_INTELLIGENCE.md).
- Explicit human GST eligibility assessment before tax-bearing vouchers are generated. Input GST is only debited to input-tax asset accounts when a reviewer selects eligible treatment; ineligible GST remains purchase expense. GSTR-2B differences remain a separate reconciliation warning.
- An Accounting review screen for reviewed invoices, vendor/account decisions, GST breakdown, voucher balancing, approval/rejection, and links back to invoice evidence.

### Planned or not yet implemented

- Journal posting of approved vouchers is not implemented. Approved vouchers remain separate from the journal ledger; no automatic posting occurs.
- Processing runs in FastAPI background tasks, not a durable distributed queue. Interrupted jobs are marked failed at startup and can be retried explicitly.
- Tesseract is an operating-system executable rather than a Python package. Scanned-document processing requires it to be installed and reachable through `TESSERACT_CMD`.
- Gemini mode is optional and sends invoice text to the configured provider; deterministic extraction is the default and does not make external AI calls.
- A full GSTR-2B reconciliation workflow, supplier payment processing, and tax-return filing are not implemented.
- Vendor matching uses deterministic GSTIN/name rules; no external identity service or machine-learning matching is used.
- Declared document and AI dependencies and workflow-related database models alone do not establish those capabilities as working features.

## Development notes

- Keep the product as a modular monolith: one frontend and one backend application with clearly separated domain modules.
- Apply schema changes through Alembic migrations; do not modify local databases manually as a substitute for migrations.
- Do not commit generated files, local uploaded documents, or secrets.
