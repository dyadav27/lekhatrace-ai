import { useCallback, useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { AlertCircle, ArrowLeft, ArrowRightLeft, Check, CircleHelp, FileUp, History, Landmark, LoaderCircle, Plus, RefreshCw, ShieldCheck } from 'lucide-react'
import './BankReconciliation.css'

type Api = (path: string, init?: RequestInit) => Promise<Response>
type LedgerAccount = { id: string; code: string; name: string }
type BankAccount = { id: string; display_name: string; bank_name: string; account_identifier: string; ifsc: string | null; currency: string; is_active: boolean; ledger_account_id: string | null }
type PreviewRow = { source_row_number: number; valid: boolean; errors: string[]; warnings: string[]; transaction_date?: string; description?: string; reference_number?: string | null; debit_paise?: number; credit_paise?: number; signed_amount_paise?: number }
type Batch = { id: string; bank_account_id: string; filename: string; status: string; columns: string[]; mapping: Record<string, string>; row_count: number; valid_row_count: number; invalid_row_count: number; debit_total: string; credit_total: string; rows: PreviewRow[]; import_result: { accepted_rows: number; invalid_rows: number; known_duplicate_rows_skipped: number } | null }
type Candidate = { id: string; candidate_record_id: string; candidate_type: string; category: string; score: number; match_signals: string[]; score_breakdown: Record<string, number>; amount_difference_paise: number; candidate_signed_amount: string | null; date_difference_days: number; explanation: string; status: string; candidate_number: string | null; candidate_date: string | null; candidate_description: string | null; voucher_number: string | null }
type Transaction = { id: string; bank_account_id: string; batch_id: string; import_filename: string | null; original_values: Record<string, string>; matching_outcome: string; transaction_date: string; value_date: string | null; description: string; reference_number: string | null; debit: string; credit: string; signed_amount: string; running_balance: string | null; source_row_number: number; status: string; candidates: Candidate[]; reconciliation: { status: string; explanation: string; candidate_record_id: string | null } | null }
type Summary = { total_imported_transactions: number; matched_transactions: number; unmatched_debits: number; unmatched_credits: number; transactions_requiring_review: number; possible_duplicates: number; matched_debit: string; matched_credit: string; unmatched_debit: string; unmatched_credit: string; balance_comparisons: { bank_account_name: string; statement_closing_balance_paise: number | null; book_balance_paise: number | null; difference_paise: number | null; note: string }[] }
type Audit = { id: string; action: string; summary: string; actor_type: string; created_at: string; details: Record<string, unknown> }
const mappingFields = [
  ['transaction_date', 'Transaction date', true], ['value_date', 'Value date', false], ['description', 'Description / narration', false],
  ['reference_number', 'Reference / UTR', false], ['debit', 'Debit', false], ['credit', 'Credit', false],
  ['amount', 'Signed amount', false], ['balance', 'Running balance', false], ['transaction_type', 'Transaction type', false],
] as const
function money(value: string | number | undefined) { const numeric = Number(value || 0); return new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR' }).format(numeric) }
function errorText(body: unknown) { return body && typeof body === 'object' && 'message' in body && typeof body.message === 'string' ? body.message : 'Banking request failed.' }
async function readJson<T>(response: Response): Promise<T> {
  const body = await response.json()
  if (!response.ok) throw new Error(errorText(body))
  return body as T
}

export function BankReconciliation({ api }: { api: Api }) {
  const [accounts, setAccounts] = useState<BankAccount[]>([])
  const [ledgerAccounts, setLedgerAccounts] = useState<LedgerAccount[]>([])
  const [transactions, setTransactions] = useState<Transaction[]>([])
  const [transactionTotal, setTransactionTotal] = useState(0)
  const [summary, setSummary] = useState<Summary | null>(null)
  const [batches, setBatches] = useState<Batch[]>([])
  const [batch, setBatch] = useState<Batch | null>(null)
  const [selectedAccount, setSelectedAccount] = useState('')
  const [editingAccount, setEditingAccount] = useState<BankAccount | null>(null)
  const [accountFormOpen, setAccountFormOpen] = useState(false)
  const [form, setForm] = useState({ display_name: '', bank_name: '', account_identifier: '', ifsc: '', ledger_account_id: '', is_active: true })
  const [statusFilter, setStatusFilter] = useState('')
  const [batchFilter, setBatchFilter] = useState('')
  const [startDate, setStartDate] = useState('')
  const [endDate, setEndDate] = useState('')
  const [directionFilter, setDirectionFilter] = useState('')
  const [transactionOffset, setTransactionOffset] = useState(0)
  const [decisionNote, setDecisionNote] = useState('')
  const [history, setHistory] = useState<Audit[]>([])
  const [historyTransaction, setHistoryTransaction] = useState('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const refreshAccounts = useCallback(async () => {
    const body = await readJson<{ items: BankAccount[]; ledger_accounts: LedgerAccount[] }>(await api('/banking/accounts'))
    setAccounts(body.items); setLedgerAccounts(body.ledger_accounts)
    setSelectedAccount((current) => current || body.items[0]?.id || '')
  }, [api])
  const refreshTransactions = useCallback(async () => {
    const params = new URLSearchParams()
    if (selectedAccount) params.set('bank_account_id', selectedAccount)
    if (statusFilter) params.set('status', statusFilter)
    if (batchFilter) params.set('batch_id', batchFilter)
    if (startDate) params.set('start_date', startDate)
    if (endDate) params.set('end_date', endDate)
    if (directionFilter) params.set('direction', directionFilter)
    params.set('offset', String(transactionOffset)); params.set('limit', '50')
    const body = await readJson<{ items: Transaction[]; total: number }>(await api(`/banking/transactions?${params}`))
    setTransactions(body.items); setTransactionTotal(body.total)
  }, [api, selectedAccount, statusFilter, batchFilter, startDate, endDate, directionFilter, transactionOffset])
  const refreshSummary = useCallback(async () => {
    const params = new URLSearchParams()
    if (selectedAccount) params.set('bank_account_id', selectedAccount)
    if (batchFilter) params.set('batch_id', batchFilter)
    if (statusFilter) params.set('status', statusFilter)
    if (directionFilter) params.set('direction', directionFilter)
    if (startDate) params.set('start_date', startDate)
    if (endDate) params.set('end_date', endDate)
    setSummary(await readJson<Summary>(await api(`/banking/intelligence/summary?${params}`)))
  }, [api, selectedAccount, batchFilter, statusFilter, directionFilter, startDate, endDate])
  const refreshBatches = useCallback(async (accountId = selectedAccount) => {
    const params = new URLSearchParams()
    if (accountId) params.set('bank_account_id', accountId)
    const body = await readJson<{ items: Batch[] }>(await api(`/banking/imports?${params}`))
    setBatches(body.items)
  }, [api, selectedAccount])
  useEffect(() => {
    let cancelled = false
    async function loadInitial() {
      try {
        const result = await readJson<{ items: BankAccount[]; ledger_accounts: LedgerAccount[] }>(await api('/banking/accounts'))
        if (cancelled) return
        setAccounts(result.items); setLedgerAccounts(result.ledger_accounts); setSelectedAccount((current) => current || result.items[0]?.id || '')
        const batchResult = await readJson<{ items: Batch[] }>(await api('/banking/imports'))
        if (!cancelled) setBatches(batchResult.items)
      } catch (cause) { if (!cancelled) setError(cause instanceof Error ? cause.message : 'Could not load bank reconciliation.') }
      finally { if (!cancelled) setLoading(false) }
    }
    void loadInitial()
    return () => { cancelled = true }
  }, [api])
  useEffect(() => {
    let cancelled = false
    async function loadTransactions() {
      try { await refreshTransactions() }
      catch (cause) { if (!cancelled) setError(cause instanceof Error ? cause.message : 'Could not load transactions.') }
    }
    void loadTransactions()
    return () => { cancelled = true }
  }, [refreshTransactions])
  useEffect(() => { void refreshSummary().catch((cause) => setError(cause instanceof Error ? cause.message : 'Could not load bank summary.')) }, [refreshSummary])

  function openAccount(account?: BankAccount) {
    setAccountFormOpen(true)
    setEditingAccount(account || null)
    setForm(account ? { display_name: account.display_name, bank_name: account.bank_name, account_identifier: account.account_identifier, ifsc: account.ifsc || '', ledger_account_id: account.ledger_account_id || '', is_active: account.is_active } : { display_name: '', bank_name: '', account_identifier: '', ifsc: '', ledger_account_id: '', is_active: true })
  }
  async function saveAccount(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true); setError(''); setNotice('')
    try {
      const body = { ...form, ledger_account_id: form.ledger_account_id || null, ifsc: form.ifsc || null, currency: 'INR' }
      await readJson(await api(editingAccount ? `/banking/accounts/${editingAccount.id}` : '/banking/accounts', {
        method: editingAccount ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      }))
      setNotice('Bank account metadata saved. Only the masked identifier is retained.'); setEditingAccount(null); setAccountFormOpen(false); await refreshAccounts()
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not save bank account.') }
    finally { setBusy(false) }
  }
  async function uploadStatement(file?: File) {
    if (!file || !selectedAccount) return
    setBusy(true); setError(''); setNotice(''); setBatch(null)
    try {
      const data = new FormData(); data.append('file', file)
      const result = await readJson<Batch>(await api(`/banking/accounts/${selectedAccount}/statement-previews`, { method: 'POST', body: data }))
      setBatch(result); setNotice(result.status === 'IMPORTED' ? 'This exact statement was already imported; showing its existing batch.' : 'Statement preview ready. Review the mapping and invalid rows before confirming.')
      await refreshBatches()
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not preview this CSV.') }
    finally { setBusy(false) }
  }
  async function remap(field: string, column: string) {
    if (!batch) return
    const mapping = { ...batch.mapping }
    if (column) mapping[field] = column
    else delete mapping[field]
    setBusy(true); setError('')
    try { setBatch(await readJson<Batch>(await api(`/banking/imports/${batch.id}/mapping`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mapping }) }))) }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not update column mapping.') }
    finally { setBusy(false) }
  }
  async function confirmImport() {
    if (!batch) return
    setBusy(true); setError(''); setNotice('')
    try {
      const result = await readJson<Batch>(await api(`/banking/imports/${batch.id}/confirm`, { method: 'POST' }))
      setBatch(result); setNotice(`Import finished: ${result.import_result?.accepted_rows || 0} rows imported, ${result.import_result?.invalid_rows || 0} invalid rows, ${result.import_result?.known_duplicate_rows_skipped || 0} known duplicates skipped.`)
      await refreshTransactions(); await refreshBatches(); await refreshSummary()
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not import this statement.') }
    finally { setBusy(false) }
  }
  async function reconcile(transactionId: string) {
    setBusy(true); setError('')
    try { await readJson(await api(`/banking/transactions/${transactionId}/reconcile`, { method: 'POST' })); await refreshTransactions() }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'Reconciliation could not run.') }
    finally { setBusy(false) }
  }
  async function decide(transactionId: string, action: 'CONFIRM' | 'REJECT' | 'IGNORE' | 'INVESTIGATE' | 'REOPEN', candidateId?: string) {
    setBusy(true); setError(''); setNotice('')
    try {
      await readJson(await api(`/banking/transactions/${transactionId}/decision`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action, candidate_id: candidateId || null, explanation: decisionNote || null }) }))
      setNotice(`Human ${action.toLowerCase()} decision recorded.`); setDecisionNote(''); await refreshTransactions(); await refreshSummary()
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Decision could not be saved.') }
    finally { setBusy(false) }
  }
  async function showHistory(transactionId: string) {
    setHistoryTransaction(transactionId); setHistory([])
    try { setHistory((await readJson<{ items: Audit[] }>(await api(`/banking/transactions/${transactionId}/history`))).items) }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not load reconciliation history.') }
  }

  const selected = accounts.find((account) => account.id === selectedAccount)
  return <section className="banking-page">
    <div className="banking-heading"><div><p className="eyebrow">BANKING WORKSPACE</p><h1>Statement reconciliation</h1><p>Import private CSV statements and review matches to posted journal entries.</p></div><span><ShieldCheck size={16} />No automatic payments or ledger posting</span></div>
    {summary && <><section className="bank-intelligence-summary"><article><small>IMPORTED</small><strong>{summary.total_imported_transactions}</strong></article><article><small>MATCHED</small><strong>{summary.matched_transactions}</strong><span>Debits {money(summary.matched_debit)} · credits {money(summary.matched_credit)}</span></article><article><small>UNMATCHED DEBITS</small><strong>{summary.unmatched_debits}</strong><span>{money(summary.unmatched_debit)}</span></article><article><small>UNMATCHED CREDITS</small><strong>{summary.unmatched_credits}</strong><span>{money(summary.unmatched_credit)}</span></article><article><small>NEEDS REVIEW</small><strong>{summary.transactions_requiring_review}</strong></article><article><small>POSSIBLE DUPLICATES</small><strong>{summary.possible_duplicates}</strong></article></section>{summary.balance_comparisons.length > 0 && <section className="banking-card bank-balance-comparison"><h2>Statement and book balance snapshots</h2><p>Imported statement closing snapshots are compared with posted bank-ledger balances. Differences require review and are not adjusted automatically.</p>{summary.balance_comparisons.map((item) => <div key={item.bank_account_name}><strong>{item.bank_account_name}</strong><span>Statement {item.statement_closing_balance_paise == null ? 'Unavailable' : money(item.statement_closing_balance_paise / 100)}</span><span>Posted books {item.book_balance_paise == null ? 'Unlinked' : money(item.book_balance_paise / 100)}</span><span>Difference {item.difference_paise == null ? 'Unavailable' : money(item.difference_paise / 100)}</span></div>)}</section>}</>}
    {error && <div className="banking-alert error"><AlertCircle size={16} />{error}</div>}{notice && <div className="banking-alert success"><Check size={16} />{notice}</div>}
    <section className="banking-card"><div className="banking-section-heading"><div><h2>Company bank accounts</h2><p>Identifiers are masked and only the last four characters are retained.</p></div><button className="button button-secondary" onClick={() => openAccount()}><Plus size={15} />Add bank account</button></div>
      {accounts.length ? <div className="bank-account-list">{accounts.map((account) => <article className={`bank-account ${account.id === selectedAccount ? 'selected' : ''}`} key={account.id}><button className="bank-account-main" onClick={() => { setSelectedAccount(account.id); setBatch(null) }}><Landmark size={18} /><span><strong>{account.display_name}</strong><small>{account.bank_name} · {account.account_identifier} · {account.currency}{account.is_active ? '' : ' · Inactive'}</small><small>{ledgerAccounts.find((entry) => entry.id === account.ledger_account_id)?.code || 'No bank ledger linked'}</small></span></button><button className="bank-edit" onClick={() => openAccount(account)}>Edit</button></article>)}</div> : <p className="bank-empty">Add a company bank account to start an import.</p>}
      {accountFormOpen || (accounts.length === 0 && !loading) ? <form className="bank-account-form" onSubmit={(event) => void saveAccount(event)}><h3>{editingAccount ? 'Edit account metadata' : 'Add bank account'}</h3><label>Display name<input required maxLength={120} value={form.display_name} onChange={(event) => setForm({ ...form, display_name: event.target.value })} placeholder="Primary current account" /></label><label>Bank name<input required maxLength={120} value={form.bank_name} onChange={(event) => setForm({ ...form, bank_name: event.target.value })} placeholder="Bank name" /></label><label>Account identifier (only last 4 saved)<input required minLength={4} maxLength={64} value={form.account_identifier} onChange={(event) => setForm({ ...form, account_identifier: event.target.value })} placeholder="Account number or masked identifier" /></label><label>IFSC (optional)<input maxLength={11} value={form.ifsc} onChange={(event) => setForm({ ...form, ifsc: event.target.value.toUpperCase() })} placeholder="ABCD0123456" /></label><label>Linked bank ledger account<select value={form.ledger_account_id} onChange={(event) => setForm({ ...form, ledger_account_id: event.target.value })}><option value="">Not linked</option>{ledgerAccounts.map((account) => <option key={account.id} value={account.id}>{account.code} · {account.name}</option>)}</select></label><label className="bank-checkbox"><input type="checkbox" checked={form.is_active} onChange={(event) => setForm({ ...form, is_active: event.target.checked })} />Active</label><div className="bank-form-actions"><button type="button" className="button button-secondary" onClick={() => { setEditingAccount(null); setAccountFormOpen(false) }}>Cancel</button><button type="submit" className="button button-primary" disabled={busy}>Save account</button></div></form> : null}
    </section>

    {selected && <section className="banking-card"><div className="banking-section-heading"><div><h2>Statement import</h2><p>{selected.display_name} · CSV only · Preview first, then confirm import.</p></div><label className="bank-upload-button"><FileUp size={16} />{busy ? 'Processing…' : 'Choose CSV'}<input type="file" accept=".csv,text/csv" disabled={busy || !selected.is_active} onChange={(event) => { void uploadStatement(event.target.files?.[0]); event.target.value = '' }} /></label></div>
      {batch && <div className="statement-preview"><div className="statement-summary"><div><small>ROWS</small><strong>{batch.row_count}</strong></div><div><small>VALID</small><strong>{batch.valid_row_count}</strong></div><div><small>INVALID</small><strong>{batch.invalid_row_count}</strong></div><div><small>DEBITS</small><strong>{money(batch.debit_total)}</strong></div><div><small>CREDITS</small><strong>{money(batch.credit_total)}</strong></div></div><p className="statement-file">{batch.filename} · {batch.status}</p>
        {batch.status === 'PREVIEW' && <><div className="bank-mapping-grid">{mappingFields.map(([field, label, required]) => <label key={field}>{label}{required ? ' *' : ''}<select value={batch.mapping[field] || ''} disabled={busy} onChange={(event) => void remap(field, event.target.value)}><option value="">Not mapped</option>{batch.columns.map((column) => <option key={`${field}-${column}`} value={column}>{column}</option>)}</select></label>)}</div><div className="bank-preview-scroll"><table><thead><tr><th>ROW</th><th>DATE</th><th>DESCRIPTION</th><th>DEBIT</th><th>CREDIT</th><th>VALIDATION</th></tr></thead><tbody>{batch.rows.slice(0, 200).map((row) => <tr key={row.source_row_number}><td>{row.source_row_number}</td><td>{row.transaction_date || '—'}</td><td>{row.description || '—'}</td><td>{row.debit_paise !== undefined ? money(row.debit_paise / 100) : '—'}</td><td>{row.credit_paise !== undefined ? money(row.credit_paise / 100) : '—'}</td><td>{row.errors.map((item) => <span className="row-error" key={item}>{item}</span>)}{row.warnings.map((item) => <span className="row-warning" key={item}>{item}</span>)}{row.valid && !row.errors.length && !row.warnings.length && 'Ready'}</td></tr>)}</tbody></table>{batch.rows.length > 200 && <small>Showing the first 200 preview rows. Counts and totals cover the full file.</small>}</div><div className="bank-preview-footer"><span>Confirming imports valid rows and reports invalid or proven duplicate rows. Transactions with uncertain duplicates are retained for review.</span><button className="button button-primary" disabled={busy || batch.valid_row_count === 0} onClick={() => void confirmImport()}>Confirm import ({batch.valid_row_count} valid)</button></div></>}
        {batch.import_result && <p className="bank-import-result">Import result: {batch.import_result.accepted_rows} accepted · {batch.import_result.invalid_rows} invalid · {batch.import_result.known_duplicate_rows_skipped} known duplicates skipped.</p>}
      </div>}
      {batches.length > 0 && <label className="bank-batch-select">Previous imports<select value={batch?.id || ''} onChange={async (event) => { const id = event.target.value; if (!id) { setBatch(null); return } try { setBatch(await readJson<Batch>(await api(`/banking/imports/${id}`))) } catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not load import batch.') } }}><option value="">Choose import batch</option>{batches.map((item) => <option key={item.id} value={item.id}>{item.filename} · {item.status} · {item.row_count} rows</option>)}</select></label>}
    </section>}

    <section className="banking-card"><div className="banking-section-heading"><div><h2>Reconciliation workspace</h2><p>Only exact-amount, direction-compatible posted journal entries can be confirmed. Scores are rule strength, not probability.</p></div><button className="button button-secondary" disabled={loading || busy} onClick={() => void refreshTransactions()}><RefreshCw size={14} />Refresh</button></div>
      <div className="bank-filters"><label>Bank account<select value={selectedAccount} onChange={(event) => { setSelectedAccount(event.target.value); setTransactionOffset(0) }}><option value="">All bank accounts</option>{accounts.map((account) => <option key={account.id} value={account.id}>{account.display_name} · {account.account_identifier}</option>)}</select></label><label>Import batch<select value={batchFilter} onChange={(event) => { setBatchFilter(event.target.value); setTransactionOffset(0) }}><option value="">All batches</option>{batches.filter((item) => item.status === 'IMPORTED').map((item) => <option key={item.id} value={item.id}>{item.filename}</option>)}</select></label><label>Status<select value={statusFilter} onChange={(event) => { setStatusFilter(event.target.value); setTransactionOffset(0) }}><option value="">All statuses</option>{['UNMATCHED', 'RECONCILED', 'IGNORED', 'NEEDS_INVESTIGATION', 'DUPLICATE_CANDIDATE'].map((value) => <option key={value}>{value}</option>)}</select></label><label>Direction<select value={directionFilter} onChange={(event) => { setDirectionFilter(event.target.value); setTransactionOffset(0) }}><option value="">All directions</option><option value="DEBIT">Debit</option><option value="CREDIT">Credit</option></select></label><label>From date<input type="date" value={startDate} onChange={(event) => { setStartDate(event.target.value); setTransactionOffset(0) }} /></label><label>To date<input type="date" value={endDate} onChange={(event) => { setEndDate(event.target.value); setTransactionOffset(0) }} /></label></div>
      {loading ? <div className="bank-empty"><LoaderCircle className="spin" />Loading bank transactions…</div> : transactions.length === 0 ? <div className="bank-empty"><ArrowRightLeft size={20} />No statement transactions match these filters.</div> : <div className="bank-transaction-list">{transactions.map((transaction) => <article className="bank-transaction" key={transaction.id}><div className="bank-transaction-top"><div><strong>{transaction.transaction_date} · {transaction.description}</strong><small>{transaction.reference_number ? `Reference ${transaction.reference_number}` : 'No reference'} · Row {transaction.source_row_number} · {transaction.import_filename || 'Statement'} · {transaction.status.replaceAll('_', ' ')} · {transaction.matching_outcome.replaceAll('_', ' ')}</small></div><strong className={Number(transaction.signed_amount) < 0 ? 'bank-outflow' : 'bank-inflow'}>{money(transaction.signed_amount)}</strong></div><div className="bank-transaction-values"><span>Debit {money(transaction.debit)}</span><span>Credit {money(transaction.credit)}</span><span>Statement balance {transaction.running_balance ? money(transaction.running_balance) : '—'}</span><span>Value date {transaction.value_date || '—'}</span></div>
        {transaction.candidates.map((candidate) => <div className="bank-candidate" key={candidate.id}><div><strong>{candidate.category} · score {candidate.score}/100 · {candidate.candidate_type.replaceAll('_', ' ')}</strong><small>{candidate.candidate_number || candidate.candidate_record_id}{candidate.voucher_number ? ` · voucher ${candidate.voucher_number}` : ''} · {candidate.candidate_date || ''}</small><p>{candidate.candidate_description || candidate.explanation}</p><div className="bank-side-by-side"><span><b>Bank</b>{transaction.transaction_date} · {money(transaction.signed_amount)} · {transaction.reference_number || 'No reference'}</span><span><b>Posted entry</b>{candidate.candidate_date || 'No date'} · {candidate.candidate_signed_amount ? money(candidate.candidate_signed_amount) : 'Unavailable'} · {candidate.candidate_number || 'No entry number'}</span></div><small>{candidate.match_signals.join(' · ')} · amount difference {money(candidate.amount_difference_paise / 100)} · date difference {candidate.date_difference_days} days</small><small>Points {Object.entries(candidate.score_breakdown).filter(([key]) => key !== 'narration_similarity_percent').map(([key, value]) => `${key.replaceAll('_', ' ')} ${value}`).join(' · ')} · narration similarity {candidate.score_breakdown.narration_similarity_percent ?? 0}%</small><p>{candidate.explanation}</p></div>{candidate.status === 'PROPOSED' && <div className="bank-candidate-actions"><button disabled={busy} onClick={() => void decide(transaction.id, 'CONFIRM', candidate.id)}>Confirm</button><button disabled={busy || !decisionNote.trim()} onClick={() => void decide(transaction.id, 'REJECT', candidate.id)}>Reject</button></div>}</div>)}
        <details className="bank-original-values"><summary>Original imported values</summary><dl>{Object.entries(transaction.original_values || {}).map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}</dl></details>
        <div className="bank-transaction-actions"><button disabled={busy || transaction.status === 'RECONCILED'} onClick={() => void reconcile(transaction.id)}><RefreshCw size={13} />Find candidates</button><button disabled={busy || transaction.status === 'RECONCILED'} onClick={() => void decide(transaction.id, 'IGNORE')}>Ignore</button><button disabled={busy || transaction.status === 'RECONCILED'} onClick={() => void decide(transaction.id, 'INVESTIGATE')}>Investigate</button>{transaction.reconciliation && <button disabled={busy} onClick={() => void decide(transaction.id, 'REOPEN')}>Reopen</button>}<button onClick={() => void showHistory(transaction.id)}><History size={13} />History</button></div>
      </article>)}</div>}{transactionTotal > 50 && <div className="bank-pagination"><span>Showing {transactionOffset + 1}–{Math.min(transactionOffset + transactions.length, transactionTotal)} of {transactionTotal}</span><button className="button button-secondary" disabled={transactionOffset === 0} onClick={() => setTransactionOffset((value) => Math.max(0, value - 50))}><ArrowLeft size={14} />Previous</button><button className="button button-secondary" disabled={transactionOffset + 50 >= transactionTotal} onClick={() => setTransactionOffset((value) => value + 50)}>Next</button></div>}
      <label className="bank-decision-note">Decision explanation<textarea value={decisionNote} maxLength={2000} onChange={(event) => setDecisionNote(event.target.value)} placeholder="Required for rejecting, ignoring, investigating, or reopening a transaction." /></label>
    </section>
    {historyTransaction && <section className="banking-card"><div className="banking-section-heading"><div><h2>Decision history</h2><p>Append-only audit events for the selected transaction.</p></div><button className="button button-secondary" onClick={() => setHistoryTransaction('')}>Close history</button></div>{history.length ? history.map((item) => <div className="bank-history-row" key={item.id}><strong>{item.action.replaceAll('_', ' ')}</strong><span>{item.summary}</span><small>{item.actor_type} · {item.created_at}</small></div>) : <p className="bank-empty"><CircleHelp size={16} />No decision history recorded yet.</p>}</section>}
    {busy && <span className="bank-busy"><LoaderCircle className="spin" size={14} />Saving…</span>}
  </section>
}
