# Financial reporting and accounting assistant

Financial statements are calculated on demand from company-scoped journal lines whose journal entry is `POSTED`. Journal entries linked to proposed or rejected vouchers are excluded. An approved voucher is not itself a posted accounting record; only a linked posted journal is eligible. Reversal entries are included at their own posting dates, so the original and reversal naturally offset in cumulative or period totals.

All calculations use `Decimal` values from the existing paise-backed money type. Reports do not write to the ledger, approve vouchers, post entries, or alter invoices. Drill-down endpoints resolve a posted entry inside the authenticated company context.

## Reporting boundaries

- The application has no dedicated opening-balance snapshot model. Opening trial balance and ledger amounts are derived from all earlier posted journal history; this is not evidence of a complete historical opening balance.
- There is no retained-earnings close workflow. The Balance Sheet reports recorded equity and does not insert accumulated profit/loss or a balancing adjustment.
- Income and expense categories use account type and the existing `sub_type`; accounts without recognized subtype are reported as unclassified. COGS, contra-account, tax and depreciation classifications are not inferred from account names.
- Fiscal year start is an integer month on Company; there is no accounting timezone/day configuration. API dates use the existing journal `Date` convention.
- Cash and bank summary shows book balances from posted journals. Imported statement running balance is labeled as a source-reported statement value, not an available balance. Only explicitly linked active bank ledger relationships are summarized.
- The General Ledger requires a company-owned account and date range. Source journal, voucher, invoice and reversal identifiers are returned where available.

## API

Authenticated, tenant-scoped read-only routes live under `/api/v1/reports`: `metadata`, `trial-balance`, `profit-and-loss`, `balance-sheet`, `general-ledger`, `cash-bank-summary`, `assistant`, and `journal-entries/{entry_id}`. The assistant uses the configured structured Gemini provider only to interpret a constrained report intent; report amounts come from deterministic services. Optional Gemini commentary is sent only a bounded report summary. No API accepts a company id as authorization input.

No report persistence model or schema migration is required.
