# Milestone 2.2: Financial Precision and Ledger Protection

## Scope

This milestone addresses financial persistence, tax-total equality, journal immutability, audit protection, and migration compatibility. It does not add invoice intake, OCR, approval, voucher posting, or journal posting APIs. The existing API still exposes authentication, company, account, and vendor foundation routes.

## Money model

Finalized INR values are represented in application code as `Decimal` rupees and stored in the database as signed `BIGINT` paise through `MoneyInPaise` in `app.core.database`. SQLite stores the values as integers; PostgreSQL uses `BIGINT`. The conversion is `ROUND_HALF_UP` to the nearest paise. Floats, booleans, non-finite values, and values outside the supported range are rejected. The current supported limit is `+/-9,999,999,999,999,999.99` rupees (`+/-999,999,999,999,999,999` paise), within signed 64-bit storage.

The conversion boundary is explicit:

- Decimal rupees to storage: `round_money` then `paise`.
- Stored paise to Decimal rupees: integer-to-Decimal conversion divided by 100; no float conversion.
- Money API fields should use `MoneyDecimal`, which accepts decimal-safe input and serializes fixed-scale strings such as `"123.45"` and `"0.10"`.
- Source invoice text remains a separate evidence value in `InvoiceFieldEvidence.extracted_value` and `source_text`; normalization does not overwrite that evidence.

Financial field classification:

| Category | Fields | Storage / handling |
| --- | --- | --- |
| Finalized money | GSTR-2B taxable/tax totals; GST reconciliation variances; invoice header and line amounts; voucher totals and lines; journal totals and lines | Integer paise in SQLite and PostgreSQL; exposed as Decimal rupees |
| Rates and percentages | Invoice line GST rate | `Numeric(7,4)` Decimal; not converted to paise |
| Confidence values | Extraction and vendor-rule confidence | `Numeric(5,4)` Decimal |
| Quantity | Invoice line quantity | `Numeric(14,4)` Decimal |
| Source/evidence | Extracted field value, source text, raw structured extraction | Text/JSON; original extracted monetary text is retained separately |

Tax calculation policy: calculate each invoice line's tax from Decimal taxable value and rate, round the line tax to paise once, then split the finalized line tax into CGST/SGST or IGST so the parts sum exactly. Header taxable and tax totals are sums of finalized line values; apply invoice round-off as its own signed paise value, then calculate the final total. `calculate_tax`, `split_gst`, and `calculate_invoice_total` implement the shared arithmetic boundary. The actual invoice line-processing workflow is not present yet, so future ingestion code must follow this policy and preserve original source text.

The SQLite and PostgreSQL schema use the same integer-paise strategy. Quantity and rate columns remain fixed-scale decimals and must not be used as currency storage.

## Tax-total integrity

The GSTR-2B tax components are stored as integer paise after revision `0003_integer_paise`. The final constraint uses exact integer equality:

`total_tax = cgst_amount + sgst_amount + igst_amount`

This avoids SQLite binary floating-point equality. Revision `fc21f4f8734e` uses a rounded-paise comparison while the legacy decimal columns still exist; revision `0003_integer_paise` converts the values and installs the exact integer check. PostgreSQL uses the same integer columns and equality.

## Journal and audit lifecycle

New journal entries begin as `DRAFT`. Draft headers and lines can be edited. A transition to `POSTED` or `REVERSED` requires at least two lines whose exact paise debit and credit sums match the header. Posted entries and lines are immutable. Corrections use a new draft reversal entry with `reverses_entry_id`; the original posted entry remains unchanged. Existing per-company uniqueness prevents duplicate voucher posting and duplicate reversal references.

SQLite triggers and PostgreSQL trigger functions enforce the lifecycle for ordinary ORM operations, ORM bulk DML, and direct SQL. They reject:

- Creating a journal entry directly as posted.
- Updating or deleting a posted/reversed entry.
- Inserting, updating, or deleting lines after the parent is posted.
- Posting a draft whose line count or totals fail validation.
- Deleting a company that has posted journal history or audit logs.

ORM listeners remain as early application feedback, but database triggers provide the actual write-path guard. Audit logs are append-only at both levels; update and delete statements are rejected. Company deletion is blocked when it would erase posted journals or audit history.

SQLite database-file owners can still drop triggers or replace the database file. PostgreSQL administrators can bypass triggers, and `TRUNCATE` is not covered by row triggers; production roles must not own the schema and must not have `TRUNCATE` privileges on ledger/audit tables. No posting service or API was added. A future posting service must flush draft lines before transitioning the entry to `POSTED` and must handle unique-key conflicts transactionally.

## Migration and SQLite behavior

The additive migration `0003_integer_paise_and_ledger_guards.py` converts legacy numeric rupee values to paise with the same half-up policy, changes monetary columns to `BIGINT`, installs database guards, and has a downgrade path. The original baseline migration is unchanged.

SQLite batch table recreation is used for type and check-constraint changes. Alembic reflects and copies table indexes and constraints. Unknown pre-existing triggers on affected tables cause read-only preflight to fail rather than being silently discarded. SQLite has no native `ALTER COLUMN TYPE`; batch rebuilds also create temporary foreign-key mismatches and can invoke delete actions if enforcement remains on during the rebuild. Therefore the migration connection enables foreign keys, runs preflight, temporarily disables enforcement only during SQLite batch DDL, then re-enables it and runs `PRAGMA foreign_key_check` before completing. A failed post-check aborts the migration. This dialect-specific temporary suspension is why migration execution must use a tested backup and must not be interrupted.

PostgreSQL uses native `ALTER COLUMN` operations, integer paise updates, PL/pgSQL trigger functions, and does not use SQLite batch rebuilds. PostgreSQL execution was not available in this run; only the dialect-specific schema/trigger definitions can be reviewed until a PostgreSQL test target is provisioned.

`app.services.migration_preflight` is read-only. It checks expected tables and columns, foreign-key orphans, cross-company references, duplicate unique-key groups, existing check predicates, invalid financial ranges, and unknown SQLite triggers. It reports counts and schema names only, and never repairs rows. The SQLite CLI accepts an explicit path and opens it with `mode=ro`:

```text
python -m app.services.migration_preflight <sqlite-path>
```

## Existing local database compatibility

Neither existing local database was migrated or modified.

- `backend/lekhat_trace.db` is the configured local database at revision `0001_initial_schema`. Read-only preflight passed against its current schema and checked data. This is not proof that every future production database is safe; run the same preflight and backup procedure immediately before any upgrade.
- `backend/lekhatrace_dev.db` also reports revision `0001_initial_schema`, but it is an older/different schema. Preflight identifies four missing tables (`agent_events`, `agent_runs`, `invoice_field_evidences`, and `vendor_accounting_rules`), many missing columns, and two account rows with unsupported `account_type` values. No row values or business details are printed. Do not apply the integrity migration to this database. Reconcile it through a separate reviewed schema/data remediation, preserving a verified backup and documenting explicit mappings for legacy account types.

## Verification

- A prior full backend run passed 27 tests on disposable SQLite databases. The current Milestone 2.2 integrity module passes all 17 tests, including the added reversal lifecycle test. Re-running the API foundation module in this Windows environment hangs while AnyIO creates its asyncio self-pipe socket pair, before the first API test starts; it needs verification in a normal test environment.
- Coverage includes exact paise persistence and repeated reads/writes, maximum money range, half-up rounding, tax calculations and totals, evidence retention, fixed-scale serialization, exact GSTR-2B tax totals, journal ORM/bulk/direct-SQL bypass attempts, draft editing/post validation, company deletion, audit immutability, tenant isolation, and invoice identity uniqueness.
- A populated disposable database migrated from `0001_initial_schema` through head and back to `0001_initial_schema`; `0.10`, `0.20`, and `0.30` persisted as integer `10`, `20`, and `30` paise and round-tripped on downgrade.
- Migration preflight passed on the configured database in read-only mode and rejected the incompatible development database without changing it.
- PostgreSQL server execution remains unverified.

## Remaining risks

1. PostgreSQL trigger execution, transaction isolation, and conversion must be verified on a disposable PostgreSQL instance before production.
2. Existing SQLite databases can contain irrecoverable cent precision loss from legacy `REAL` storage at large values. Preflight rejects out-of-range values but cannot reconstruct cents already rounded by SQLite.
3. Future invoice extraction and posting code must compute and persist `invoice_identity_key`, preserve extracted text, apply line-level tax rounding, flush draft lines before posting, and handle unique-key races.
4. Database owners and administrators can alter schemas or disable protections; production permissions, backups, and migration operations remain part of the ledger control design.
