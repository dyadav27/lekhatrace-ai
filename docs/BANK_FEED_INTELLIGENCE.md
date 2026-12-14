# Bank Feed Intelligence

## Existing architecture reused

Milestone 16 extends the existing modular-monolith banking workflow. `BankAccount`, `BankStatementImportBatch`, `BankTransaction`, `BankReconciliationCandidate`, and `BankReconciliation` remain the only bank reconciliation models. `app.services.banking` continues to own private CSV previews/imports, candidate generation, company-scoped decisions, and transaction history. Financial exceptions continue to use `ExceptionFinding`, evidence, finding history, and the existing deterministic scan. Human decisions continue to use `AuditLog`.

Existing controls retained: only private CSV statements are claimed as supported; monetary storage uses integer paise; imports require explicit confirmation; matching considers `POSTED` journal entries only on the bank account's explicitly linked ledger; vouchers are not candidates; confirmation is one-to-one; partial/grouped matching is unsupported; posted journal values are immutable; decisions are human-authorized; tenant keys and foreign keys scope all reads and writes.

## CSV normalization and duplicate handling

The supported documented CSV layout and manually remappable aliases are listed in [BANK_STATEMENT_RECONCILIATION.md](BANK_STATEMENT_RECONCILIATION.md). The importer preserves imported row values, normalized dates, value dates, references, debit/credit amounts, and running balance. It rejects rows with both debit and credit, zero or unrepresentable values, invalid dates, malformed columns, and invalid precision. Per-row issues remain in the batch preview. The importer does not claim universal bank-statement support or live bank connectivity.

The same statement hash for one bank account reuses the existing batch. Confirming an imported batch returns the prior result. PostgreSQL locks the import batch during confirmation; uniqueness on batch row and reference fingerprint is the final guard. Repeated exact reference/date/amount rows are skipped; uncertain same-date/amount/description rows remain reviewable as duplicate candidates. Possible duplicate records are never automatically deleted.

## Matching engine version 2.0

Candidates are grouped by posted journal entry and use the signed net amount of the company's linked bank-ledger lines. A conflicting debit/credit direction is rejected before candidate persistence. A previously confirmed entry allocated to another bank transaction is excluded. Candidate discovery is permitted when the normalized transaction reference matches, or when the amount and direction match within 30 days. Narration similarity can help discover a candidate only alongside an exact amount and a date within seven days; narration alone is never sufficient.

The explainable rule-strength formula is:

| Signal | Points |
| --- | ---: |
| Exact amount | 40 |
| Compatible debit/credit direction | 20 |
| Exact normalized reference | 30 |
| Posting date proximity: 0–3 / 4–7 / 8–30 days | 10 / 7 / 3 |
| Narration similarity >= 0.68 / >= 0.40 | 5 / 3 |
| Existing vendor name appears in narration | 5 |

Scores cap at 100 and are not probabilities. Date comparison uses the nearer of transaction date and value date. Reference strings are normalized only for matching; original strings remain available. Common payment rails such as NEFT, IMPS, RTGS, UPI, ACH, ECS, NACH, POS, and ATM are removed only as leading narration prefixes. The similarity implementation is deterministic `SequenceMatcher`; no LLM calculates scores.

Candidate quality labels retain the existing `STRONG` (85–100), `POSSIBLE` (60–84), and `WEAK` (<60) thresholds. Transaction outcomes are reported separately: `EXACT_MATCH_CANDIDATE`, `HIGH_CONFIDENCE_CANDIDATE`, `POSSIBLE_MATCH`, `AMBIGUOUS_MATCH` (top proposed scores within 10 points), `NO_MATCH`, `ALREADY_RECONCILED`, and `REVIEW_REQUIRED`. A candidate is only a suggestion. Confirmation additionally rechecks that the linked posted entry still exists, direction remains compatible, and the linked bank-ledger amount matches exactly. Amount/reference/date evidence never automatically confirms a reconciliation.

## Duplicate and financial intelligence rules

Import duplicate warnings require repeated reference/date/amount or same date/amount with a repeated description; repeated amount alone is not enough. Exact duplicates are skipped at import confirmation, while uncertain duplicates remain as visible records. Existing financial-intelligence findings are reused:

- `bank.unmatched` reports debit/credit transactions still awaiting reconciliation or investigation.
- `bank.duplicate_candidate` records potential repeated debits or credits as review findings.
- `bank.multiple_reconciliation_candidates` reports multiple proposed matches.
- `bank.reconciliation_support_changed` reports confirmed matches whose material support changed.
- `bank.unusual_amount` compares against at least ten prior transactions on that company's bank account and uses five times the historical median as a LOW-confidence review signal (severity MEDIUM).
- `bank.running_balance_movement` compares adjacent imported rows in a batch where both running balances are present; it reports the difference and never changes a transaction.

Finding evidence retains source transaction, batch, and bank-account references. Findings do not create journals or alter matching decisions. Existing finding identity and source-hash behavior preserves resolved/dismissed findings unless the supporting source changes. Repeated round-amount pattern detection is not enabled: this dataset has no policy threshold that reliably distinguishes suspicious frequency from ordinary payroll, tax, or recurring payments.

## Human review, history, and concurrency

The bank reconciliation workspace shows the bank transaction beside its posted-entry candidate, amount/date differences, reference and narration signals, score components, source batch, original imported values, and append-only decision history. Reviewers may confirm an exact compatible candidate, reject a proposed candidate, confirm a different proposed candidate, ignore/investigate with a required note, or reopen a confirmed/review-required match. The client cannot send a score or directly set a final reconciliation state.

Confirmation takes row locks on the bank transaction, candidate, reconciliation, and selected posted journal entry where the database supports `SELECT FOR UPDATE`. A partial unique index prevents one posted journal entry from being confirmed against two bank transactions; a transaction unique constraint prevents duplicate reconciliation rows. Repeated confirmation of the same confirmed candidate returns the existing decision. Reopening retains audit history. SQLite ignores row locks and is only a local-development/test setup; these guarantees require PostgreSQL runtime/concurrency verification before making a multi-worker safety claim. No allocation model exists, so split/partial matches remain unsupported and exact one-to-one amount equality is required.

## Summary and APIs

`GET /api/v1/banking/intelligence/summary` and paginated `GET /api/v1/banking/transactions` accept company bank account, import batch, date, direction, and status filters. Summary totals are derived from imported paise values. Balance comparison separately reports the latest imported running-balance snapshot and posted bank-ledger balance for each account, their as-of date, and any difference; a discrepancy is not silently treated as equality or corrected. Transaction details do not expose private statement storage keys.

The existing authenticated `POST /transactions/{id}/reconcile`, `/decision`, and `/history` routes remain. The `banking` API adds the intelligence summary route and direction filtering. Existing financial-intelligence findings are available through the existing findings API.

## Copilot integration

The existing copilot registry adds read-only tools for unmatched transactions, transaction details, multiple candidates, bank reconciliation summaries, duplicate findings, bank financial findings, and status explanations. Company scoping is applied in the underlying services. A Copilot request to confirm/reconcile a match is explained and routed to `/app/banking`; no match, state, journal, or account is changed by Copilot. No bank data was sent to an external provider in tests.

## Migration and limitations

Alembic revision `0014_bank_match_score_breakdown` adds only the JSON score-component column to the existing candidate table; it creates no duplicate banking, audit, or accounting models. Partial matching, bank APIs/open-banking, bank PDF imports, automated journal creation, and round-amount alerts are out of scope. PostgreSQL row-lock and uniqueness behavior has not been exercised in this environment. Browser workflows also require runtime verification against an authenticated test company.
