# Bank Statement Import and Reconciliation

## Scope and safety

Milestone 10 supports private CSV statements in INR. It does not parse PDF statements or call a bank or AI provider. An import is previewed and explicitly confirmed. Importing and matching never create payment records, mark invoices paid, approve vouchers, create journals, post ledger entries, or change GST treatment.

The current product has no payment model or journal posting API. Reconciliation therefore considers only existing `POSTED` journal entries that contain a line on the bank ledger account explicitly linked to the company bank account. Draft and approved vouchers, invoices, and unrelated journal entries are not candidates. If no such posted journal entry exists, there is nothing eligible to match.

## Bank account metadata

Only `OWNER` and `ACCOUNTANT` can create or update bank account metadata. The API accepts an account identifier but retains only its last four alphanumeric characters. Responses return the masked identifier. The optional linked chart account must be active, company-owned, and an asset. Currency is currently limited to INR. Banking passwords, PINs, and OTPs are neither requested nor stored.

## CSV workflow

1. Upload a `.csv` statement to a company bank account.
2. Review detected headers and adjust field mappings.
3. Inspect normalized rows, validation errors, duplicate warnings, and debit/credit totals.
4. Explicitly confirm import. Valid rows are imported; invalid rows and proven duplicate references are counted in the response.

The original CSV is stored under the private upload root using a generated company-scoped key. Import APIs do not return the storage key or source bytes. Preview and normalized values remain company-scoped. The file-size, row-count, and field-byte limits are configured by `MAX_BANK_STATEMENT_SIZE_BYTES`, `MAX_BANK_STATEMENT_ROWS`, and `MAX_BANK_STATEMENT_FIELD_BYTES` (defaults: 10 MiB, 10,000 rows, and 8 KiB per field).

Dates accept common ISO and day-first Indian formats. Debit/credit columns or a signed amount column are supported. Decimal inputs must be exactly representable in paise; no financial value is rounded. The sign convention is **money received is positive; money paid is negative**. Debit and credit totals are nonnegative integer paise. Running-balance differences are warnings and never alter a transaction amount.

The exact same file for the same bank account resolves to its existing batch. An exact repeated reference/date/amount fingerprint is skipped with a reported duplicate count. Identical transactions without a reliable reference are retained and marked as duplicate candidates; date, description, and amount alone never cause a row to be discarded.

## Deterministic match rules

The engine evaluates posted journal lines for the linked bank ledger account. Signals include exact amount, bank direction, exact normalized reference in the journal entry/voucher reference text, date proximity, and vendor name in the transaction description. A match requires an exact reference, or exact amount plus matching direction and a date within 30 days. Amount alone is not a match condition.

Scores are explainable rule-strength scores, **not probabilities**: exact amount (40), direction (20), reference (30), date proximity (0–10), vendor name (10), capped at 100. Categories are `STRONG` (85–100), `POSSIBLE` (60–84), and `WEAK` (0–59). Amount differences and date differences are returned for review.

Only a human can confirm, reject, ignore, investigate, or reopen. Confirmation is one-to-one: a posted journal record cannot be confirmed against a second bank transaction. Partial/split payments are not supported. Reconciliation decisions and import actions append audit events. Re-running matching does not reset rejected candidates or replace confirmed decisions; changed confirmed candidate signals move the reconciliation to `REVIEW_REQUIRED` for human action.

## API outline

- `GET/POST /api/v1/banking/accounts`; `PUT /accounts/{id}`
- `POST /accounts/{id}/statement-previews`
- `GET /imports`, `GET /imports/{id}`, `PUT /imports/{id}/mapping`, `POST /imports/{id}/confirm`
- `GET /transactions` with account, batch, status, and date filters; `GET /transactions/{id}`
- `POST /transactions/{id}/reconcile`, `POST /transactions/{id}/decision`, `GET /transactions/{id}/history`

All resources are company-scoped. Import and decision operations require an owner, accountant, or CA reviewer; bank account administration is restricted to owners and accountants.

## Database and verification notes

Alembic revision `0009_bank_statement_reconciliation` adds company-scoped accounts, import batches, transactions, candidates, and reconciliations with composite tenant foreign keys, financial/status checks, indexes, and uniqueness protections. The revision was exercised on a disposable SQLite database only. PostgreSQL was not available for runtime verification; its partial unique indexes and composite foreign keys are expected to use PostgreSQL-compatible constructs but remain unverified in that environment.

No migration was run against an existing development database. There is no retention/deletion interface for source statements in this milestone; operators should account for private statement files and batch rows in existing backup and retention procedures.
