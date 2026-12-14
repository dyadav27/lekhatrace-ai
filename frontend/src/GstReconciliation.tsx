import { useCallback, useEffect, useMemo, useState } from 'react'
import { Check, FileUp, History, RefreshCw, ShieldAlert } from 'lucide-react'
import './GstReconciliation.css'

type Api = (path: string, init?: RequestInit) => Promise<Response>
type Item = Record<string, any>
const statusLabels: Record<string, string> = {
  MATCHED: 'Matched', MATCHED_WITH_TOLERANCE: 'Matched within one paise', VALUE_MISMATCH: 'Taxable value mismatch',
  TAX_MISMATCH: 'GST component mismatch', INVOICE_DETAILS_MISMATCH: 'Invoice details mismatch',
  MISSING_IN_GSTR2B: 'Missing in GSTR-2B', MISSING_IN_BOOKS: 'Missing in books',
  POSSIBLE_DUPLICATE: 'Possible duplicate', AMBIGUOUS_MATCH: 'Ambiguous match', NEEDS_REVIEW: 'Needs review',
}
const currentPeriod = (() => { const now = new Date(); return `${now.getFullYear()}${String(now.getMonth() + 1).padStart(2, '0')}` })()

async function read<T>(response: Promise<Response> | Response): Promise<T> {
  const resolved = await response; const body = await resolved.json()
  if (!resolved.ok) throw new Error(body.message || body.detail || 'GST reconciliation request failed.')
  return body as T
}

export function GstReconciliation({ api }: { api: Api }) {
  const [period, setPeriod] = useState(currentPeriod)
  const [summary, setSummary] = useState<Item | null>(null)
  const [imports, setImports] = useState<Item[]>([])
  const [invoices, setInvoices] = useState<Item[]>([])
  const [preview, setPreview] = useState<Item | null>(null)
  const [history, setHistory] = useState<Record<string, Item[]>>({})
  const [selectedFile, setSelectedFile] = useState<File | null>(null)
  const [busy, setBusy] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [itcDraft, setItcDraft] = useState<Record<string, { eligibility: string; amount: string; reason: string }>>({})
  const [matchDraft, setMatchDraft] = useState<Record<string, { invoice_id: string; reason: string }>>({})
  const [registrations, setRegistrations] = useState<Item[]>([])
  const [selectedRegistration, setSelectedRegistration] = useState('')
  const [returnPreparations, setReturnPreparations] = useState<Item[]>([])
  const [selectedPreparation, setSelectedPreparation] = useState<Item | null>(null)
  const [returnHistory, setReturnHistory] = useState<Item[]>([])
  const [registrationDraft, setRegistrationDraft] = useState({ gstin: '', state_code: '', display_name: '' })
  const [issueComment, setIssueComment] = useState('Reviewed against linked source records.')
  const [reviewComment, setReviewComment] = useState('Reviewed against return source records.')

  const query = useMemo(() => new URLSearchParams({ return_period: period }), [period])
  const load = useCallback(async () => {
    try {
      const statusQuery = new URLSearchParams(query)
      if (statusFilter) statusQuery.set('status', statusFilter)
      const [nextSummary, batchList, bookList] = await Promise.all([
        read<Item>(api(`/gst-reconciliation/reconciliations?${statusQuery}`)),
        read<Item>(api('/gst-reconciliation/imports?limit=30')),
        read<Item>(api(`/gst-reconciliation/book-invoices?${query}`)),
      ])
      setSummary(nextSummary); setImports(batchList.items); setInvoices(bookList.items)
      setLoaded(true)
      setItcDraft((current) => Object.fromEntries(nextSummary.items.map((item: Item) => [item.id, current[item.id] || {
        eligibility: item.itc.eligibility, amount: item.itc.eligible_amount || '', reason: item.itc.reason || ''
      }])))
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'GST data could not be loaded.'); setLoaded(true) }
  }, [api, query, statusFilter])
  const loadReturnData = useCallback(async () => {
    const [registrationResult, preparationResult] = await Promise.all([
      read<Item>(api('/gst-returns/registrations')),
      read<Item>(api(`/gst-returns/preparations?registration_id=${selectedRegistration}&tax_period=${period}&limit=50`)),
    ])
    setRegistrations(registrationResult.items)
    setSelectedRegistration((current) => current || registrationResult.items[0]?.id || '')
    setReturnPreparations(preparationResult.items)
    setSelectedPreparation((current) => (current ? preparationResult.items.find((item: Item) => item.id === current.id) : null) || preparationResult.items[0] || null)
  }, [api, period, selectedRegistration])
  useEffect(() => {
    let cancelled = false
    const statusQuery = new URLSearchParams(query)
    if (statusFilter) statusQuery.set('status', statusFilter)
    Promise.all([
      read<Item>(api(`/gst-reconciliation/reconciliations?${statusQuery}`)),
      read<Item>(api('/gst-reconciliation/imports?limit=30')),
      read<Item>(api(`/gst-reconciliation/book-invoices?${query}`)),
    ]).then(([nextSummary, batchList, bookList]) => {
      if (cancelled) return
      setSummary(nextSummary); setImports(batchList.items); setInvoices(bookList.items); setLoaded(true)
      setItcDraft((current) => Object.fromEntries(nextSummary.items.map((item: Item) => [item.id, current[item.id] || {
        eligibility: item.itc.eligibility, amount: item.itc.eligible_amount || '', reason: item.itc.reason || ''
      }])))
    }).catch((cause) => { if (!cancelled) { setError(cause instanceof Error ? cause.message : 'GST data could not be loaded.'); setLoaded(true) } })
    return () => { cancelled = true }
  }, [api, query, statusFilter])
  useEffect(() => { void loadReturnData().catch((cause) => setError(cause instanceof Error ? cause.message : 'GST return preparations could not be loaded.')) }, [loadReturnData])

  async function addRegistration() {
    setBusy(true); setError('')
    try {
      await read<Item>(api('/gst-returns/registrations', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(registrationDraft) }))
      setRegistrationDraft({ gstin: '', state_code: '', display_name: '' }); await loadReturnData()
      setNotice('GST registration saved for return preparation.')
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not save GST registration.') }
    finally { setBusy(false) }
  }
  async function prepareReturn(returnType: 'GSTR1' | 'GSTR3B', controlledRevision = false) {
    const registrationId = selectedRegistration || registrations[0]?.id
    if (!registrationId) { setError('Add or select a GST registration before preparing a return.'); return }
    setBusy(true); setError(''); setNotice('')
    try {
      const result = await read<Item>(api('/gst-returns/preparations', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ registration_id: registrationId, tax_period: period, return_type: returnType, controlled_revision: controlledRevision }) }))
      setSelectedPreparation(result); setNotice(`${returnType} preparation version ${result.version} calculated. This is not a filing.`); await loadReturnData()
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Return preparation failed.') }
    finally { setBusy(false) }
  }
  async function transitionReturn(action: 'SUBMIT_REVIEW' | 'APPROVE' | 'LOCK') {
    if (!selectedPreparation) return
    setBusy(true); setError('')
    try {
      const result = await read<Item>(api(`/gst-returns/preparations/${selectedPreparation.id}/transition`, { method: 'POST',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action, comments: reviewComment.trim() }) }))
      setSelectedPreparation(result); setNotice(`Preparation status changed to ${result.status}. No return was filed.`)
      const historyResult = await read<Item>(api(`/gst-returns/preparations/${result.id}/history`)); setReturnHistory(historyResult.items)
      await loadReturnData()
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Review action failed.') }
    finally { setBusy(false) }
  }
  async function acknowledgeIssue(issueIndex: number) {
    if (!selectedPreparation || issueComment.trim().length < 3) return
    setBusy(true); setError('')
    try {
      const result = await read<Item>(api(`/gst-returns/preparations/${selectedPreparation.id}/issues/acknowledge`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ issue_index: issueIndex, comments: issueComment.trim() }) }))
      setSelectedPreparation(result); setNotice('Validation item acknowledgement recorded in review history.')
      const historyResult = await read<Item>(api(`/gst-returns/preparations/${result.id}/history`)); setReturnHistory(historyResult.items)
      await loadReturnData()
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not acknowledge validation item.') }
    finally { setBusy(false) }
  }
  async function selectPreparation(item: Item) {
    setSelectedPreparation(item); setReturnHistory([])
    try { const result = await read<Item>(api(`/gst-returns/preparations/${item.id}/history`)); setReturnHistory(result.items) }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'Preparation history could not be loaded.') }
  }

  async function previewFile() {
    if (!selectedFile) return
    setBusy(true); setError(''); setNotice('')
    try {
      const form = new FormData(); form.append('file', selectedFile)
      const result = await read<Item>(api(`/gst-reconciliation/imports/preview?return_period=${period}`, { method: 'POST', body: form }))
      setPreview(result); setNotice('Import preview created. Review every row before confirmation.')
      await load()
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Import preview failed.') }
    finally { setBusy(false) }
  }
  async function confirmImport() {
    if (!preview) return
    setBusy(true); setError('')
    try { const result = await read<Item>(api(`/gst-reconciliation/imports/${preview.id}/confirm`, { method: 'POST' })); setPreview(result); setNotice(`Import confirmed; ${result.inserted_count ?? 0} valid row(s) added.`); await load() }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'Import confirmation failed.') }
    finally { setBusy(false) }
  }
  async function reconcile() {
    setBusy(true); setError(''); setNotice('')
    try { await read(api(`/gst-reconciliation/reconcile?return_period=${period}`, { method: 'POST' })); setNotice('Reconciliation completed from recorded invoices and imported GSTR-2B data.'); await load() }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'Reconciliation failed.') }
    finally { setBusy(false) }
  }
  async function matchAction(item: Item, action: string) {
    const draft = matchDraft[item.id] || { invoice_id: item.invoice?.id || '', reason: '' }
    setBusy(true); setError('')
    try {
      await read(api(`/gst-reconciliation/reconciliations/${item.id}/match-decision`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action, invoice_id: action === 'MANUAL_MATCH' ? draft.invoice_id : undefined, reason: draft.reason || 'Reviewed by company user.' }) }))
      setNotice('Human match decision saved to audit history.'); await load()
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Match decision failed.') }
    finally { setBusy(false) }
  }
  async function saveItc(item: Item) {
    const draft = itcDraft[item.id] || { eligibility: 'PENDING_REVIEW', amount: '', reason: '' }
    setBusy(true); setError('')
    try {
      await read(api(`/gst-reconciliation/reconciliations/${item.id}/itc-decision`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ eligibility: draft.eligibility, eligible_amount: draft.eligibility === 'PARTIALLY_ELIGIBLE' ? draft.amount : null, reason: draft.reason || 'Human review required.' }) }))
      setNotice('ITC review decision saved. This does not claim ITC or change accounting records.'); await load()
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'ITC decision failed.') }
    finally { setBusy(false) }
  }
  async function toggleHistory(id: string) {
    try { const result = await read<Item>(api(`/gst-reconciliation/reconciliations/${id}/history`)); setHistory((current) => ({ ...current, [id]: result.items })) }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'Decision history unavailable.') }
  }

  const rows: Item[] = summary?.items || []
  const counts = summary?.counts || {}
  const categories = [
    ['MATCHED', 'Matched'], ['MATCHED_WITH_TOLERANCE', 'Within tolerance'], ['VALUE_MISMATCH', 'Value mismatch'],
    ['TAX_MISMATCH', 'Tax mismatch'], ['INVOICE_DETAILS_MISMATCH', 'Details mismatch'],
    ['MISSING_IN_GSTR2B', 'Missing in GSTR-2B'], ['MISSING_IN_BOOKS', 'Missing in books'],
    ['POSSIBLE_DUPLICATE', 'Possible duplicates'], ['AMBIGUOUS_MATCH', 'Ambiguous'], ['NEEDS_REVIEW', 'Needs review'],
  ]
  return <section className="page-content gst-reconciliation">
    <header className="page-heading"><div><p className="eyebrow">PURCHASE GST REVIEW</p><h1>GST reconciliation</h1><p className="page-subtitle">Compare company purchase invoices with GSTR-2B records. Portal presence is evidence for review, not an ITC approval.</p></div><label className="gst-period">Return period<input type="month" value={`${period.slice(0, 4)}-${period.slice(4)}`} onChange={(event) => setPeriod(event.target.value.replace('-', ''))} /></label></header>
    {error && <div className="alert alert-error" role="alert"><ShieldAlert size={16} />{error}</div>}{notice && <div className="alert alert-success"><Check size={16} />{notice}</div>}
    <section className="documents-panel gst-return-workspace">
      <div className="section-heading"><div><span className="eyebrow">RETURN PREPARATION · INTERNAL REVIEW ONLY</span><h2>GST compliance workspace</h2><p>Deterministic monthly return snapshots from reviewed source records. This workspace does not file returns.</p></div></div>
      {!registrations.length && <div className="gst-registration-form"><p>No GST registration is available yet. Add a registration to begin return preparation.</p><input aria-label="GSTIN" placeholder="GSTIN" maxLength={15} value={registrationDraft.gstin} onChange={(event) => setRegistrationDraft({ ...registrationDraft, gstin: event.target.value.toUpperCase() })} /><input aria-label="Registration state code" placeholder="State code" maxLength={2} value={registrationDraft.state_code} onChange={(event) => setRegistrationDraft({ ...registrationDraft, state_code: event.target.value })} /><input aria-label="Registration name" placeholder="Registration name (optional)" value={registrationDraft.display_name} onChange={(event) => setRegistrationDraft({ ...registrationDraft, display_name: event.target.value })} /><button className="button button-secondary" disabled={busy || registrationDraft.gstin.length !== 15 || registrationDraft.state_code.length !== 2} onClick={() => void addRegistration()}>Add registration</button></div>}
      {!!registrations.length && <div className="gst-return-controls"><label>GST registration<select value={selectedRegistration} onChange={(event) => setSelectedRegistration(event.target.value)}>{registrations.map((registration: Item) => <option key={registration.id} value={registration.id}>{registration.gstin}{registration.display_name ? ` · ${registration.display_name}` : ''}</option>)}</select></label><button className="button button-secondary" disabled={busy} onClick={() => void prepareReturn('GSTR1')}>Prepare GSTR-1</button><button className="button button-secondary" disabled={busy} onClick={() => void prepareReturn('GSTR3B')}>Prepare GSTR-3B</button></div>}
      {!!returnPreparations.length && <div className="gst-return-history"><strong>Preparations for {period}</strong>{returnPreparations.map((item: Item) => <button className={`text-button ${selectedPreparation?.id === item.id ? 'selected' : ''}`} key={item.id} onClick={() => void selectPreparation(item)}>{item.gstin} · {item.return_type} · v{item.version} · {item.status}</button>)}</div>}
      {selectedPreparation && <div className="gst-preparation-detail">
        <div className="gst-preparation-heading"><div><h3>{selectedPreparation.return_type} · {selectedPreparation.gstin} · {selectedPreparation.tax_period}</h3><p>FY {selectedPreparation.financial_year} · Version {selectedPreparation.version} · Rules {selectedPreparation.ruleset_version} · Calculated {new Date(selectedPreparation.calculation_at).toLocaleString()}</p></div><span className="status-pill">{selectedPreparation.status}</span></div>
        {selectedPreparation.is_stale && <div className="alert alert-error" role="alert">Source records changed after this snapshot. Recalculate through a controlled revision.</div>}
        <div className="gst-return-summary-grid">{Object.entries(selectedPreparation.summary || {}).filter(([key, value]) => typeof value !== 'object' && key !== 'note').map(([key, value]) => <article className="metric-card" key={key}><span>{key.replaceAll('_', ' ')}</span><strong>{value == null ? 'Not available' : String(value)}</strong></article>)}{Object.entries(selectedPreparation.summary?.tax_components || {}).map(([key, value]) => <article className="metric-card" key={`tax-${key}`}><span>{key.toUpperCase()}</span><strong>{value == null ? 'Not available' : `₹${String(value)}`}</strong></article>)}{Object.entries(selectedPreparation.summary?.human_approved_eligible_itc || {}).map(([key, value]) => <article className="metric-card" key={`itc-${key}`}><span>Eligible ITC · {key.toUpperCase()}</span><strong>{value == null ? 'Not available' : `₹${String(value)}`}</strong></article>)}</div>
        {selectedPreparation.summary?.outward_supplies && <div className="gst-return-subsections"><h4>Outward supplies</h4><div className="gst-return-summary-grid"><article className="metric-card"><span>Taxable turnover</span><strong>{selectedPreparation.summary.outward_supplies.taxable_turnover == null ? 'Not available' : `₹${selectedPreparation.summary.outward_supplies.taxable_turnover}`}</strong></article>{Object.entries(selectedPreparation.summary.outward_supplies.tax_components || {}).map(([key, value]) => <article className="metric-card" key={key}><span>{key.toUpperCase()}</span><strong>{value == null ? 'Not available' : `₹${String(value)}`}</strong></article>)}</div>{Object.entries(selectedPreparation.summary.outward_supplies.categories || {}).map(([category, values]: [string, any]) => <article className="gst-return-category" key={category}><strong>{category.replaceAll('_', ' ')}</strong><span>{values.invoice_count} source(s) · Taxable ₹{values.taxable_value}</span><span>IGST ₹{values.igst} · CGST ₹{values.cgst} · SGST ₹{values.sgst} · Cess ₹{values.cess}</span></article>)}</div>}
        {selectedPreparation.summary?.purchase_invoice_tax && <div className="gst-return-subsections"><h4>Purchase and GSTR-2B evidence</h4><div className="gst-return-summary-grid">{Object.entries(selectedPreparation.summary.purchase_invoice_tax).map(([key, value]) => <article className="metric-card" key={`book-${key}`}><span>Purchase tax · {key.toUpperCase()}</span><strong>{value == null ? 'Not available' : `₹${String(value)}`}</strong></article>)}{Object.entries(selectedPreparation.summary.gstr2b_tax || {}).map(([key, value]) => <article className="metric-card" key={`2b-${key}`}><span>GSTR-2B tax · {key.toUpperCase()}</span><strong>{value == null ? 'Not available' : `₹${String(value)}`}</strong></article>)}{Object.entries(selectedPreparation.summary.human_rejected_ineligible_itc || {}).map(([key, value]) => <article className="metric-card" key={`ineligible-${key}`}><span>Human rejected ITC · {key.toUpperCase()}</span><strong>{value == null ? 'Not available' : `₹${String(value)}`}</strong></article>)}</div><p>Matched GSTR-2B records: {selectedPreparation.summary.matched_gstr2b_records ?? 'Not available'} · Mismatched: {selectedPreparation.summary.mismatched_gstr2b_records ?? 'Not available'} · Ambiguous: {selectedPreparation.summary.ambiguous_gstr2b_records ?? 'Not available'} · Missing: {selectedPreparation.summary.missing_gstr2b_records ?? 'Not available'}</p></div>}
        {selectedPreparation.summary?.note && <p className="gst-period-note">{selectedPreparation.summary.note}</p>}
        <div className="gst-return-issues"><h4>Validation and review findings ({selectedPreparation.issues?.length || 0})</h4>{selectedPreparation.issues?.length ? <><label>Reviewer acknowledgement note<input value={issueComment} onChange={(event) => setIssueComment(event.target.value)} /></label>{selectedPreparation.issues.map((issue: Item, index: number) => <article key={`${issue.rule_id}-${index}`}><span className={`status-pill status-${String(issue.severity).toLowerCase()}`}>{issue.severity} · {issue.resolution_status}</span><strong>{issue.rule_id}</strong><p>{issue.explanation}</p>{issue.source_ids?.map((id: string) => <span className="gst-source-id" key={id}>Source record {id}</span>)}{issue.severity === 'REVIEW_REQUIRED' && issue.resolution_status !== 'ACKNOWLEDGED' && <button className="button button-secondary" disabled={busy || selectedPreparation.is_stale} onClick={() => void acknowledgeIssue(index)}>Acknowledge review item</button>}{issue.resolution?.comments && <small>{issue.resolution.comments}</small>}</article>)}</> : <p>No validation findings were generated from available sources.</p>}</div>
        <div className="gst-return-sources"><h4>Source records ({selectedPreparation.sources?.length || 0})</h4>{selectedPreparation.sources?.slice(0, 100).map((source: Item) => <article key={`${source.source_type}-${source.source_id}`}><strong>{source.source_type} · {source.invoice_number || source.source_id}</strong><span>{source.invoice_date || ''} · {source.category || source.itc_eligibility || ''}</span><span>Taxable ₹{source.taxable_value ?? '—'} · CGST ₹{source.cgst ?? source.purchase_tax?.cgst ?? '—'} · SGST ₹{source.sgst ?? source.purchase_tax?.sgst ?? '—'} · IGST ₹{source.igst ?? source.purchase_tax?.igst ?? '—'}</span><small>Source ID {source.source_id}{source.document_id ? <> · <a href={`/app/review/${source.document_id}`}>Open invoice review</a></> : ''}</small>{source.evidence_ids?.map((id: string) => <small key={id}>Evidence {id}</small>)}</article>)}</div>
        <div className="gst-return-review-actions"><label>Review comment<input value={reviewComment} onChange={(event) => setReviewComment(event.target.value)} /></label><button className="button button-secondary" disabled={busy || selectedPreparation.is_stale || selectedPreparation.status !== 'READY_FOR_REVIEW' || reviewComment.trim().length < 3} onClick={() => void transitionReturn('SUBMIT_REVIEW')}>Submit for review</button><button className="button button-secondary" disabled={busy || selectedPreparation.is_stale || selectedPreparation.status !== 'REVIEWED' || reviewComment.trim().length < 3} onClick={() => void transitionReturn('APPROVE')}>Approve internally</button><button className="button button-secondary" disabled={busy || selectedPreparation.is_stale || selectedPreparation.status !== 'APPROVED' || reviewComment.trim().length < 3} onClick={() => void transitionReturn('LOCK')}>Lock approved version</button>{selectedPreparation.is_stale && <button className="button button-primary" disabled={busy} onClick={() => void prepareReturn(selectedPreparation.return_type, true)}>Create controlled revision</button>}</div>
        <div className="gst-return-approval-history"><h4>Review and approval history</h4>{returnHistory.length ? returnHistory.map((event: Item) => <p key={event.id}><strong>{event.action}</strong> · {event.previous_status} → {event.new_status} · {new Date(event.decided_at).toLocaleString()} · {event.comments || ''}</p>) : <p>No human review decisions recorded.</p>}</div>
        <p className="gst-period-note">Approval means internal review only. No return has been filed or submitted to a GST portal.</p>
      </div>}
    </section>
    <section className="documents-panel gst-import-panel"><div><span className="eyebrow">PRIVATE IMPORT</span><h2>GSTR-2B CSV</h2><p>Supported columns: supplier_gstin, supplier_name, invoice_number, invoice_date, taxable_value, cgst, sgst, igst; optional cess. Dates: YYYY-MM-DD or DD/MM/YYYY. Amounts use rupees with up to two decimals.</p></div><input type="file" accept=".csv,text/csv" onChange={(event) => { setSelectedFile(event.target.files?.[0] || null); setPreview(null) }} /><button className="button button-secondary" disabled={!selectedFile || busy} onClick={() => void previewFile()}><FileUp size={16} />Preview import</button>{preview?.status !== 'CONFIRMED' && preview && <button className="button button-primary" disabled={busy || preview.valid_count === 0} onClick={() => void confirmImport()}>Confirm {preview.valid_count} valid rows</button>}</section>
    {preview && <section className="documents-panel gst-preview"><h2>Import preview · {preview.filename}</h2><p>{preview.valid_count} valid · {preview.invalid_count} invalid · SHA-256 {preview.content_sha256}</p><div className="gst-row-list">{preview.rows.map((row: Item) => <div className={`gst-preview-row ${row.valid ? '' : 'invalid'}`} key={row.row_number}><strong>Row {row.row_number} · {row.supplier_name || 'Supplier missing'} · {row.invoice_number || 'Invoice number missing'}</strong><span>{row.valid ? 'Valid' : row.errors.join(' ')}</span><small>Taxable {row.taxable_value} · CGST {row.cgst_amount} · SGST {row.sgst_amount} · IGST {row.igst_amount} · Cess {row.cess_amount}</small></div>)}</div></section>}
    <div className="gst-actions"><button className="button button-primary" disabled={busy} onClick={() => void reconcile()}><RefreshCw size={16} className={busy ? 'spin' : ''} />Run reconciliation</button><button className="button button-secondary" disabled={busy} onClick={() => { setBusy(true); void load().finally(() => setBusy(false)) }}>Refresh</button></div>
    <div className="metric-grid gst-counts">{categories.map(([key, label]) => <article className="metric-card" key={key}><span>{label}</span><strong>{counts[key] || 0}</strong><small>Current return period</small></article>)}</div>
    {summary && <p className="gst-period-note">{summary.total_records} reconciliation item(s) · Human-decided ITC amount: ₹{summary.eligible_itc_amount}. These values are not filed or claimed amounts.</p>}
    <div className="section-heading gst-section-heading"><div><h2>Reconciliation items</h2><p>Matched values are deterministic; unresolved items require a company reviewer.</p></div><select aria-label="Filter GST reconciliation status" value={statusFilter} onChange={(event) => setStatusFilter(event.target.value)}><option value="">All statuses</option>{Object.entries(statusLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></div>
    <section className="gst-record-list">{!loaded ? <div className="state-panel">Loading GST reconciliation…</div> : rows.length ? rows.map((item) => {
      const draft = matchDraft[item.id] || { invoice_id: item.invoice?.id || '', reason: '' }
      const tax = item.comparison?.book || {}; const external = item.comparison?.gstr2b || {}
      const itc = itcDraft[item.id] || { eligibility: item.itc.eligibility, amount: item.itc.eligible_amount || '', reason: item.itc.reason || '' }
      return <article className="documents-panel gst-record" key={item.id}><header><div><span className={`status-pill status-${item.status.toLowerCase()}`}>{statusLabels[item.status] || item.status}</span><h3>{item.invoice?.invoice_number || item.gstr2b?.invoice_number || 'Invoice record'}</h3><p>{item.invoice?.supplier_name || item.gstr2b?.supplier_name || 'Supplier unavailable'} · {item.invoice?.supplier_gstin || item.gstr2b?.supplier_gstin || 'GSTIN unavailable'}</p></div><button className="text-button" onClick={() => void toggleHistory(item.id)}><History size={15} />Audit history</button></header>
        <div className="gst-values"><div><strong>Books</strong><span>Invoice {item.invoice?.invoice_date || '—'}</span><span>Taxable ₹{tax.taxable_value ?? item.invoice?.taxable_value ?? '—'}</span><span>CGST ₹{tax.cgst_amount ?? item.invoice?.cgst ?? '—'} · SGST ₹{tax.sgst_amount ?? item.invoice?.sgst ?? '—'}</span><span>IGST ₹{tax.igst_amount ?? item.invoice?.igst ?? '—'} · Cess ₹{tax.cess_amount ?? item.invoice?.cess ?? '—'}</span></div><div><strong>GSTR-2B</strong><span>Invoice {item.gstr2b?.invoice_date || '—'}</span><span>Taxable ₹{external.taxable_value ?? item.gstr2b?.taxable_value ?? '—'}</span><span>CGST ₹{external.cgst_amount ?? item.gstr2b?.cgst ?? '—'} · SGST ₹{external.sgst_amount ?? item.gstr2b?.sgst ?? '—'}</span><span>IGST ₹{external.igst_amount ?? item.gstr2b?.igst ?? '—'} · Cess ₹{external.cess_amount ?? item.gstr2b?.cess ?? '—'}</span></div></div>
        {!!item.mismatch_reasons?.length && <ul className="gst-reasons">{item.mismatch_reasons.map((reason: string) => <li key={reason}>{reason}</li>)}</ul>}
        <div className="gst-human-controls"><label>Link book invoice<select value={draft.invoice_id} onChange={(event) => setMatchDraft((current) => ({ ...current, [item.id]: { ...draft, invoice_id: event.target.value } }))}><option value="">Choose invoice</option>{invoices.map((invoice) => <option key={invoice.id} value={invoice.id}>{invoice.invoice_number} · {invoice.supplier_name} · {invoice.invoice_date}</option>)}</select></label><label>Review reason<input value={draft.reason} onChange={(event) => setMatchDraft((current) => ({ ...current, [item.id]: { ...draft, reason: event.target.value } }))} placeholder="Reason for match decision" /></label><button className="button button-secondary" disabled={busy || !item.gstr2b || !draft.invoice_id} onClick={() => void matchAction(item, 'MANUAL_MATCH')}>Manual match</button><button className="button button-secondary" disabled={busy || !item.invoice || !item.gstr2b} onClick={() => void matchAction(item, 'CONFIRM')}>Confirm match</button><button className="text-button" disabled={busy} onClick={() => void matchAction(item, 'REJECT')}>Reject suggestion</button>{item.decision_status !== 'PENDING' && <button className="text-button" disabled={busy} onClick={() => void matchAction(item, 'REOPEN')}>Reopen review</button>}<span className="status-pill">{item.decision_status === 'PENDING' ? 'Automatic suggestion' : `Human ${item.decision_status.toLowerCase()}`}</span></div>
        <div className="gst-itc-controls"><strong>Separate ITC eligibility review</strong><span>Pending review until a human decides. Does not alter voucher, ledger, or journal values.</span><select value={itc.eligibility} onChange={(event) => setItcDraft((current) => ({ ...current, [item.id]: { ...itc, eligibility: event.target.value } }))}><option value="PENDING_REVIEW">Pending review</option><option value="ELIGIBLE">Eligible</option><option value="INELIGIBLE">Ineligible</option><option value="PARTIALLY_ELIGIBLE">Partially eligible</option></select>{itc.eligibility === 'PARTIALLY_ELIGIBLE' && <input type="number" min="0" step="0.01" value={itc.amount} placeholder="Eligible amount (₹)" onChange={(event) => setItcDraft((current) => ({ ...current, [item.id]: { ...itc, amount: event.target.value } }))} />}<input value={itc.reason} placeholder="Human decision reason" onChange={(event) => setItcDraft((current) => ({ ...current, [item.id]: { ...itc, reason: event.target.value } }))} /><button className="button button-primary" disabled={busy || (!item.invoice && itc.eligibility !== 'PENDING_REVIEW')} onClick={() => void saveItc(item)}>Save ITC decision</button><span className="status-pill">{item.itc.source.replaceAll('_', ' ')}</span></div>
        {history[item.id] && <div className="gst-audit-list">{history[item.id].map((event) => <p key={event.id}><strong>{event.action}</strong> · {new Date(event.created_at).toLocaleString()} · {event.summary} {event.details?.reason && `· ${event.details.reason}`}</p>)}</div>}
      </article>
    }) : <section className="documents-panel state-panel empty-state"><strong>No reconciliation items for this return period</strong><span>Import a preview and confirm valid rows, then run reconciliation. No records are created automatically from GSTR-2B.</span></section>}</section>
    <section className="documents-panel gst-history"><h2>Import history</h2>{imports.length ? imports.map((batch) => <div key={batch.id}><span>{batch.filename} · {batch.return_period} · {batch.status}</span><span>{batch.row_count} rows · {batch.invalid_count} invalid</span></div>) : <p>No imports yet.</p>}</section>
  </section>
}
