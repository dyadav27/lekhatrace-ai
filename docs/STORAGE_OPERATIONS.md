# Document storage operations

## Layout and access

`UPLOAD_DIR` is the private storage root. At application startup, the canonical path is checked for parent traversal, symlinks/junctions, and overlap with the frontend static root. Unsafe paths prevent startup with a generic error. The API stores objects as `<company UUID>/<generated UUID>.<pdf|png|jpg|jpeg>` and temporary uploads as `<company UUID>/.staging-<random UUID>`. The upload root must be on a filesystem with atomic same-volume publication, and writable only by the API service account and authorized operators. Do not serve this directory from a web server or expose it through a shared drive.

The original filename is metadata only. Database records contain a generated storage key, size, SHA-256, content type, page count and tenant. Public API schemas never return the storage key.

## Upload and recovery lifecycle

1. The API accepts bounded multipart requests and validates file type, size and parser limits while writing a private staging object.
2. Under a company quota lock, it checks tenant-scoped documents and active operations for matching content, then reserves bytes in a committed `upload_operations` row with state `STAGING`.
3. The operation advances to `PUBLISHING`. Publication is idempotent and does not overwrite an existing object: same-volume hard-link creation is used where available; Windows uses atomic same-volume rename, which fails on an existing destination.
4. The API inserts the `documents` row, changes the operation to `UPLOADED`, and appends the audit event in one database transaction. It removes any remaining staging link after commit.
5. A crash before publication leaves a recoverable operation and staging object. A crash after publication leaves the operation and published file. A crash after the final database commit leaves a valid document row; leftover staging cleanup is safe to retry. Failed operations continue reserving quota until their matching files are verified absent and state `CLEANED` is committed.

The database and filesystem are not one atomic transaction. Never delete a published object just because an HTTP request failed. The operation row is the recovery identity. Verified `PUBLISHING` files and stale `STAGING` files can be finalized by explicit reconciliation repair; duplicate conflicts are retained and reserved until reviewed cleanup succeeds.

## Reconciliation

Run from `backend` after configuring the same environment and database as the API:

```powershell
python -m app.services.document_reconciliation
```

The default is a read-only dry run that prints a structured JSON report. It detects untracked staging files, untracked published files, pending operations with missing files, stale operations, pending published objects, invalid references and document rows with missing files. Unexpected symlinks are reported and never traversed. Document rows are not rewritten automatically.

After reviewing the report and taking a backup, verified publication/staging recovery requires an explicit apply flag:

```powershell
python -m app.services.document_reconciliation --apply-repairs --resume-published --resume-staging
```

Deleting stale orphan files is a separate destructive action and requires both flags:

```powershell
python -m app.services.document_reconciliation --apply-repairs --cleanup-orphans --cleanup-stale-operations --approve-destructive-cleanup
```

The cleanup only considers stale generated files with no document reference and revalidates root containment, operation ownership, size, hash, and symlinks. Operation cleanup persists `CLEANED` only after all verified files are absent. Repair and deletion intent/outcome events are appended to the tenant audit log; pass `--operator-user-id` when the operator belongs to the affected company. Without it, actions are attributed to the system actor. Schedule reconciliation during a quiet window with upload workers paused; filesystem and database inventories cannot be made atomic while uploads are active. Preserve the JSON report with the maintenance record. Events contain identifiers and outcomes, never file contents or document text.

## Quotas and concurrency

Defaults are 1 GiB of stored plus reserved invoice bytes per company, four concurrent uploads per API process, two concurrent parser workers per API process, and a 10 MiB maximum file size. Configure through `COMPANY_STORAGE_QUOTA_BYTES`, `MAX_CONCURRENT_UPLOADS`, `MAX_CONCURRENT_PARSERS`, and `MAX_UPLOAD_FILE_SIZE_BYTES`. Quota accounting includes in-flight `STAGING`, `PUBLISHING`, and `FAILED` operation reservations. `CLEANED` operations release their reservation only after verified cleanup is committed; completed operations are represented by their document row and are not counted twice.

PostgreSQL quota admission locks the company row while checking usage and committing the reservation, so application replicas serialize quota reservations for that tenant. The semaphore and company lock are process-local. SQLite does not provide the row-level locking used by this design; its quota safety is only established for requests handled by one API process. Do not use SQLite tests as proof of multi-process quota correctness. Production should use PostgreSQL and verify the locking behavior with the production driver and deployment topology. A shared multi-host semaphore requires an external coordinator and is not included.

Capacity exhaustion returns HTTP 429; quota exhaustion returns HTTP 413. The public `/api/v1/documents/config` endpoint exposes only user-facing format and parser limits; it does not reveal secrets or deployment credentials.

## Parser limits

PDF and image parsers run in a killable child process bounded by `PDF_PARSE_TIMEOUT_SECONDS` (default 10 seconds). Per-worker memory is capped by `PARSER_MEMORY_LIMIT_BYTES` (default 512 MiB) and CPU by `PARSER_CPU_LIMIT_SECONDS` (default 5 seconds): POSIX uses `RLIMIT_AS`/`RLIMIT_CPU`; Windows uses a Job Object process-memory/CPU-time limit. A worker that cannot apply its limits fails closed. PDF page count is capped by `MAX_PDF_PAGES` (default 500). Images are capped by `MAX_IMAGE_WIDTH` and `MAX_IMAGE_HEIGHT` (default 12,000 each) and 25 million pixels, and Pillow decompression-bomb warnings are treated as validation failures. Only PDF, PNG and JPEG are accepted. Encrypted, malformed, oversized or timed-out documents receive sanitized validation errors. No OCR, embedded script execution or attachment extraction is performed.

The parser timeout is per document and `MAX_CONCURRENT_PARSERS` bounds parser processes per API process. These controls are not a cluster-wide cap; deploy a worker-level OS/container limit as a second boundary. PostgreSQL reconciliation uses session advisory locks across workers; SQLite falls back to process-local locking. PostgreSQL behavior still requires production-driver verification. Parser versions and browser behavior should be reviewed when dependencies are upgraded.

## Preview, retention, backup and restore

PDF inline preview is disabled in the frontend; authenticated attachment download is used instead. PNG and JPEG previews use fetched blobs and are never served inline from the storage directory. The API download response uses attachment disposition, `nosniff`, and private no-store caching.

No automatic retention/deletion policy is implemented. Define a retention schedule with the customer and legal requirements before deployment; document deletion must coordinate immutable audit history, database rows, and storage objects. Do not manually remove files for a live tenant.

Back up the database and storage root as a coordinated set, retaining the operation table and document rows. Restore both to a consistent point, then run reconciliation in dry-run mode. Keep backups encrypted at rest and access-controlled. Test restoration periodically; copying only the database or only the storage root can produce missing-file or orphan findings.

## Production limitations

- PostgreSQL runtime integration has not been verified in this milestone; the configured PostgreSQL driver is not evidence of successful production behavior.
- Local filesystem storage assumes one shared durable volume and same-volume atomic hard-link/rename semantics. Multi-node object storage is not implemented.
- Concurrency admission is per process, not global across replicas.
- Quota checks rely on PostgreSQL company-row locks across replicas; SQLite supports only process-local serialization here.
- Reconciliation does not automatically rewrite missing document rows or remove young orphan objects. Destructive cleanup requires operator review and explicit flags.
- Monitor filesystem capacity, failed/stale operation counts, parser timeout rates, reconciliation findings and backup restore outcomes.
