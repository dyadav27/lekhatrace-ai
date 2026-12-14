import { useEffect, useState } from 'react'
import './FinancialReports.css'

type Api = (path: string, init?: RequestInit) => Promise<Response>
type Account = { id: string; code: string; name: string; account_type: string }
type Payload = Record<string, any>

async function read<T>(response: Response | Promise<Response>): Promise<T> {
  const resolved = await response
  const body = await resolved.json()
  if (!resolved.ok) throw new Error(body.message || body.detail || 'The report could not be loaded.')
  return body as T
}

export function FinancialReports({ api }: { api: Api }) {
  const [metadata, setMetadata] = useState<Payload | null>(null)
  const [report, setReport] = useState<Payload | null>(null)
  const [kind, setKind] = useState('trial-balance')
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [periodPreset, setPeriodPreset] = useState('current_fiscal_year')
  const [account, setAccount] = useState('')
  const [compare, setCompare] = useState(false)
  const [question, setQuestion] = useState('')
  const [explain, setExplain] = useState(false)
  const [assistant, setAssistant] = useState<Payload | null>(null)
  const [journalDetail, setJournalDetail] = useState<Payload | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => { void read<Payload>(api('/reports/metadata')).then((value) => {
    setMetadata(value); setStart(value.periods.current_fiscal_year.start_date); setEnd(value.periods.current_fiscal_year.end_date)
  }).catch((cause) => setError(cause instanceof Error ? cause.message : 'Reporting metadata unavailable.')) }, [api])

  async function loadReport(nextKind = kind, ledger = account) {
    if (!start || !end) return
    setBusy(true); setError(''); setAssistant(null)
    try {
      const query = new URLSearchParams({ start_date: start, end_date: end })
      if (nextKind === 'trial-balance') setReport(await read(api(`/reports/trial-balance?${query}`)))
      else if (nextKind === 'profit-and-loss') {
        if (ledger) query.set('account_id', ledger)
        query.set('compare_previous', String(compare)); setReport(await read(api(`/reports/profit-and-loss?${query}`)))
      } else if (nextKind === 'cash-bank-summary') setReport(await read(api(`/reports/cash-bank-summary?${query}`)))
      else if (nextKind === 'balance-sheet') setReport(await read(api(`/reports/balance-sheet?as_of_date=${end}`)))
      else if (nextKind === 'general-ledger' && ledger) { query.set('account_id', ledger); setReport(await read(api(`/reports/general-ledger?${query}`))) }
      else setReport(null)
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'The report could not be loaded.') }
    finally { setBusy(false) }
  }

  async function ask() {
    setBusy(true); setError(''); setReport(null)
    try { setAssistant(await read(api('/reports/assistant', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ question, explain_with_ai: explain }) }))) }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'The assistant request failed.') }
    finally { setBusy(false) }
  }

  async function openJournal(entryId: string) {
    setBusy(true); setError('')
    try { setJournalDetail(await read(api(`/reports/journal-entries/${entryId}`))) }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'Journal detail is unavailable.') }
    finally { setBusy(false) }
  }

  function tableRows(value: Payload) {
    const rows = value.rows || value.items || (value.report_type === 'BALANCE_SHEET'
      ? [...(value.assets || []).map((row: Payload) => ({ ...row, report_group: 'Asset' })),
        ...(value.liabilities || []).map((row: Payload) => ({ ...row, report_group: 'Liability' })),
        ...(value.equity || []).map((row: Payload) => ({ ...row, report_group: 'Equity' }))]
      : [])
    return rows.map((row: Payload, index: number) => <tr key={row.account_id || row.bank_account_id || index}><td>{row.report_group ? `${row.report_group}: ` : ''}{row.account_code ? `${row.account_code} · ${row.account_name}` : row.account_name || row.bank_account_name || row.journal_reference || '—'}</td><td>{row.account_type || row.sub_type || row.description || row.transaction_date || ''}</td><td>{row.opening_debit ?? row.period_debit ?? row.amount ?? row.receipts ?? row.debit ?? ''}</td><td>{row.opening_credit ?? row.period_credit ?? row.credit ?? row.payments ?? ''}</td><td>{row.closing_debit ?? row.closing_credit ?? row.running_balance ?? row.closing_book_balance ?? ''}</td><td>{row.general_ledger_url && <button className="text-button" onClick={() => { setKind('general-ledger'); setAccount(row.account_id); void loadReport('general-ledger', row.account_id) }}>Open ledger</button>}{row.journal_url && <button className="text-button" onClick={() => void openJournal(row.journal_entry_id)}>Journal</button>}{row.document_id && <a href={`/app/review/${row.document_id}`}>Invoice</a>}</td></tr>)
  }

  return <section className="page-content financial-reports">
    <header className="page-heading"><div><p className="eyebrow">POSTED ACCOUNTING RECORDS</p><h1>Financial reports</h1><p className="page-subtitle">Calculated from eligible posted journal entries. Figures are deterministic; limitations are shown with each report.</p></div></header>
    {error && <div className="alert alert-error" role="alert">{error}</div>}
    <section className="documents-panel reports-controls">
      <label>Report<select value={kind} onChange={(event) => { setKind(event.target.value); setReport(null); setAssistant(null) }}><option value="trial-balance">Trial Balance</option><option value="profit-and-loss">Profit and Loss</option><option value="balance-sheet">Balance Sheet</option><option value="general-ledger">General Ledger</option><option value="cash-bank-summary">Cash and Bank Summary</option><option value="assistant">AI Accounting Assistant</option></select></label>
      {kind !== 'assistant' && <><label>Period<select value={periodPreset} onChange={(event) => { const preset = event.target.value; setPeriodPreset(preset); const dates = metadata?.periods?.[preset]; if (dates) { setStart(dates.start_date); setEnd(dates.end_date) } }}><option value="current_month">Current month</option><option value="current_fiscal_quarter">Current fiscal quarter</option><option value="current_fiscal_year">Current fiscal year</option><option value="custom">Custom dates</option></select></label><label>Start date<input type="date" value={start} onChange={(event) => { setStart(event.target.value); setPeriodPreset('custom') }} disabled={kind === 'balance-sheet'} /></label><label>{kind === 'balance-sheet' ? 'As of date' : 'End date'}<input type="date" value={end} onChange={(event) => { setEnd(event.target.value); setPeriodPreset('custom') }} /></label></>}
      {['profit-and-loss', 'general-ledger'].includes(kind) && <label>Ledger account<select value={account} onChange={(event) => setAccount(event.target.value)}><option value="">{kind === 'general-ledger' ? 'Choose account' : 'All accounts'}</option>{(metadata?.accounts || []).map((item: Account) => <option value={item.id} key={item.id}>{item.code} · {item.name}</option>)}</select></label>}
      {kind === 'profit-and-loss' && <label className="report-check"><input type="checkbox" checked={compare} onChange={(event) => setCompare(event.target.checked)} /> Compare previous period</label>}
      {kind !== 'assistant' && <button className="button button-primary" disabled={busy || !metadata || (kind === 'general-ledger' && !account)} onClick={() => void loadReport()}>{busy ? 'Loading…' : 'Run report'}</button>}
      {kind === 'assistant' && <div className="report-ask"><textarea value={question} onChange={(event) => setQuestion(event.target.value)} minLength={4} maxLength={2000} placeholder="Ask about a financial report and period…" /><label className="report-check"><input type="checkbox" checked={explain} onChange={(event) => setExplain(event.target.checked)} /> Request Gemini commentary on the calculated summary (if configured)</label><button className="button button-primary" disabled={busy || question.trim().length < 4} onClick={() => void ask()}>{busy ? 'Interpreting…' : 'Ask assistant'}</button></div>}
    </section>
    {kind === 'assistant' && metadata && <p className="report-mode">Natural-language interpretation: {metadata.ai_interpretation_available ? 'configured provider available' : 'unavailable; deterministic report pages remain available'}. The assistant cannot calculate figures itself.</p>}
    {assistant && <section className="documents-panel report-result"><h2>{assistant.status === 'COMPLETED' ? 'Calculated response' : assistant.status.replaceAll('_', ' ')}</h2><p>{assistant.explanation || assistant.clarification}</p>{assistant.interpreted_request && <pre>{JSON.stringify(assistant.interpreted_request, null, 2)}</pre>}{assistant.report && <><p className="report-mode">Calculation mode: {assistant.mode}; commentary source: {assistant.explanation_source}</p><ReportSummary value={assistant.report} /></>}{assistant.warnings?.map((warning: string) => <p className="report-warning" key={warning}>{warning}</p>)}</section>}
    {journalDetail && <section className="documents-panel report-result" aria-label="Posted journal detail"><div className="section-heading"><h2>{journalDetail.entry_number} · {journalDetail.posting_date}</h2><button className="button button-secondary" onClick={() => setJournalDetail(null)}>Close</button></div><p>{journalDetail.narration}{journalDetail.is_reversal ? ` · Reversal: ${journalDetail.reversal_reason || 'recorded reversal'}` : ''}</p><div className="report-table-wrap"><table><thead><tr><th>Ledger</th><th>Description</th><th>Debit</th><th>Credit</th></tr></thead><tbody>{journalDetail.lines.map((line: Payload) => <tr key={line.id}><td>{line.account_code} · {line.account_name}</td><td>{line.description}</td><td>{line.debit}</td><td>{line.credit}</td></tr>)}</tbody></table></div>{journalDetail.document_id && <p><a href={`/app/review/${journalDetail.document_id}`}>Open source invoice</a></p>}</section>}
    {report && <section className="documents-panel report-result"><h2>{report.report_type?.replaceAll('_', ' ')}</h2><p>{report.period ? `${report.period.start_date} through ${report.period.end_date}` : `As of ${report.as_of_date}`}</p><ReportSummary value={report} />
      <div className="report-table-wrap"><table><thead><tr><th>Account / source</th><th>Type / description</th><th>Debit / movement</th><th>Credit / movement</th><th>Closing / balance</th><th>Sources</th></tr></thead><tbody>{tableRows(report)}</tbody></table>{!((report.rows || report.items || []).length || report.assets?.length || report.liabilities?.length || report.equity?.length) && <p className="report-empty">No eligible posted records in this period.</p>}</div>
      {report.warnings?.map((warning: string) => <p className="report-warning" key={warning}>{warning}</p>)}
    </section>}
  </section>
}

function ReportSummary({ value }: { value: Payload }) {
  const totals = value.totals || {}
  const fields = value.report_type === 'PROFIT_AND_LOSS' ? ['revenue', 'expenses', 'net_profit_or_loss'] : value.report_type === 'BALANCE_SHEET' ? ['assets', 'liabilities', 'equity', 'difference'] : value.report_type === 'GENERAL_LEDGER' ? ['opening_balance', 'full_period_closing_balance', 'total'] : Object.keys(totals)
  return <div className="report-summary">{fields.map((key) => <article key={key}><span>{key.replaceAll('_', ' ')}</span><strong>{value[key] ?? totals[key] ?? '—'}</strong></article>)}{value.balanced !== undefined && <article><span>Balance status</span><strong>{value.balanced ? 'Balanced' : 'Difference found'}</strong></article>}</div>
}
