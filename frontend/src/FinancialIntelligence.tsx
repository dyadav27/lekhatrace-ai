import { useCallback, useEffect, useState } from 'react'
import { AlertCircle, BrainCircuit, Check, CircleAlert, Clock3, LoaderCircle, RefreshCw, Search, ShieldCheck, X } from 'lucide-react'
import './FinancialIntelligence.css'

type Api = (path: string, init?: RequestInit) => Promise<Response>
type Finding = { id: string; type: string; severity: string; status: string; title: string; description: string; rule_id: string; rule_version: string; first_seen_at: string; last_seen_at: string; related_records: { source_type: string; source_id: string }[]; relevant_data: Record<string, unknown>; explanation: Record<string, unknown>; explanation_source: string; assigned_user_id: string | null; evidence?: { id: string; source_type: string; source_id: string; field_name: string | null; snapshot: Record<string, unknown>; available: boolean }[]; history?: { id: string; actor_user_id: string | null; action: string; previous_status: string | null; new_status: string | null; explanation: string | null; created_at: string }[] }
type Scan = { id: string; status: string; started_at: string; completed_at: string | null; counts: Record<string, number>; rules: { rule_id: string; status?: string; findings?: number }[]; errors: { rule_id: string; error_type: string }[]; records_inspected: number }
type BankAccountOption = { id: string; display_name: string }
type MemberOption = { user_id: string; full_name: string; email: string; role: string }
const read = async <T,>(response: Response): Promise<T> => { const body = await response.json(); if (!response.ok) throw new Error(body.detail || body.message || 'Financial intelligence request failed.'); return body as T }
const timestamp = (v: string) => new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(v))

export function FinancialIntelligence({ api }: { api: Api }) {
  const [items, setItems] = useState<Finding[]>([])
  const [overview, setOverview] = useState({ open: 0, investigating: 0, resolved: 0, dismissed: 0, high_critical: 0 })
  const [selected, setSelected] = useState<Finding | null>(null)
  const [scan, setScan] = useState<Scan | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [status, setStatus] = useState('OPEN')
  const [severity, setSeverity] = useState('')
  const [type, setType] = useState('')
  const [accountId, setAccountId] = useState('')
  const [accounts, setAccounts] = useState<BankAccountOption[]>([])
  const [members, setMembers] = useState<MemberOption[]>([])
  const [startDate, setStartDate] = useState('')
  const [endDate, setEndDate] = useState('')
  const [note, setNote] = useState('')

  const load = useCallback(async () => {
    setError('')
    try {
      const params = new URLSearchParams()
      if (status) params.set('status', status)
      if (severity) params.set('severity', severity)
      if (type) params.set('exception_type', type)
      if (accountId) params.set('account_id', accountId)
      if (startDate) params.set('start_date', startDate)
      if (endDate) params.set('end_date', endDate)
      const result = await read<{ items: Finding[]; overview: typeof overview }>(await api(`/financial-intelligence/findings?${params}`))
      setItems(result.items); setOverview(result.overview)
      const scans = await read<{ items: Scan[] }>(await api('/financial-intelligence/scans'))
      setScan(scans.items[0] || null)
      const bankAccounts = await read<{ items: BankAccountOption[] }>(await api('/banking/accounts'))
      setAccounts(bankAccounts.items)
      const memberResult = await read<{ items: MemberOption[] }>(await api('/financial-intelligence/members'))
      setMembers(memberResult.items)
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not load financial findings.') }
    finally { setLoading(false) }
  }, [api, status, severity, type, accountId, startDate, endDate])

  useEffect(() => {
    const timer = window.setTimeout(() => { void load() }, 0)
    return () => window.clearTimeout(timer)
  }, [load])

  async function runScan() {
    setBusy(true); setError(''); setNotice('')
    try { const result = await read<Scan>(await api('/financial-intelligence/scans', { method: 'POST' })); setScan(result); setNotice(`Scan ${result.status.toLowerCase()}: ${result.counts.findings_detected || 0} finding(s) detected.`); await load() }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not run scan.') }
    finally { setBusy(false) }
  }

  async function openFinding(item: Finding) {
    setError(''); setNotice('')
    try { setSelected(await read<Finding>(await api(`/financial-intelligence/findings/${item.id}`))) }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not load finding details.') }
  }

  async function act(action: 'INVESTIGATE' | 'RESOLVE' | 'DISMISS' | 'REOPEN' | 'NOTE' | 'ASSIGN') {
    if (action !== 'INVESTIGATE' && action !== 'NOTE' && !window.confirm(`Are you sure you want to ${action.toLowerCase()} this finding?`)) return
    if (['INVESTIGATE', 'RESOLVE', 'DISMISS', 'NOTE'].includes(action) && !note.trim()) { setError('Add an explanation before continuing.'); return }
    if (!selected) return
    setBusy(true); setError('')
    try {
      const updated = await read<Finding>(await api(`/financial-intelligence/findings/${selected.id}/actions`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action, explanation: note.trim() || undefined, assigned_user_id: action === 'ASSIGN' ? assignedUserId : undefined }) }))
      setSelected(updated); setNote(''); setNotice(`Finding ${action.toLowerCase()} action saved.`); await load()
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not save investigation action.') }
    finally { setBusy(false) }
  }

  const [assignedUserId, setAssignedUserId] = useState('')

  async function explainWithAi() {
    if (!selected) return
    setBusy(true); setError('')
    try {
      const result = await read<{ source: string; explanation: Record<string, unknown> }>(await api(`/financial-intelligence/findings/${selected.id}/explanation`, { method: 'POST' }))
      setSelected({ ...selected, explanation: result.explanation, explanation_source: result.source })
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not generate an explanation.') }
    finally { setBusy(false) }
  }

  return <section className="page-content financial-intelligence">
    <header className="page-heading"><div><p className="eyebrow">EVIDENCE LINKED ACCOUNTING</p><h1>Financial intelligence</h1><p className="page-subtitle">Deterministic checks surface items for an accountant to investigate. Findings are not proof of error.</p></div><button className="button button-primary" onClick={() => void runScan()} disabled={busy}><RefreshCw size={16} className={busy ? 'spin' : ''} />{busy ? 'Working…' : 'Run checks'}</button></header>
    {error && <div className="alert alert-error"><AlertCircle size={17} /><span>{error}</span><button onClick={() => setError('')} aria-label="Dismiss"><X size={16} /></button></div>}
    {notice && <div className="alert alert-success"><Check size={16} /><span>{notice}</span><button onClick={() => setNotice('')} aria-label="Dismiss"><X size={16} /></button></div>}
    <div className="metric-grid fi-metrics"><article className="metric-card"><span>Open findings</span><strong>{overview.open}</strong><small>Require accountant review</small></article><article className="metric-card metric-error"><span>High or critical</span><strong>{overview.high_critical}</strong><small>Open or investigating</small></article><article className="metric-card metric-warn"><span>Investigating</span><strong>{overview.investigating}</strong><small>Human review in progress</small></article><article className="metric-card metric-good"><span>Resolved</span><strong>{overview.resolved}</strong><small>Human-resolved findings</small></article></div>
    <div className="fi-last-scan"><Clock3 size={16} /><span>{scan ? <>Latest scan: <strong>{scan.status}</strong> · {timestamp(scan.started_at)} · {scan.records_inspected} records inspected{scan.errors.length ? ` · ${scan.errors.length} rule error(s)` : ''}</> : 'No financial intelligence scan has been run.'}</span></div>
    <div className="section-heading"><div><h2>Findings</h2><p>Select an item to inspect its rule, source records and investigation history.</p></div><div className="table-actions"><label className="fi-filter"><Search size={15} /><select aria-label="Filter severity" value={severity} onChange={(e) => setSeverity(e.target.value)}><option value="">All severities</option>{['INFORMATIONAL', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL'].map((v) => <option key={v}>{v}</option>)}</select></label><select className="filter-select" aria-label="Filter status" value={status} onChange={(e) => setStatus(e.target.value)}><option value="">All statuses</option>{['OPEN', 'INVESTIGATING', 'RESOLVED', 'DISMISSED'].map((v) => <option key={v}>{v}</option>)}</select><select className="filter-select" aria-label="Filter type" value={type} onChange={(e) => setType(e.target.value)}><option value="">All types</option>{Array.from(new Set(items.map((x) => x.type))).map((v) => <option key={v}>{v}</option>)}</select><select className="filter-select" aria-label="Filter bank account" value={accountId} onChange={(e) => setAccountId(e.target.value)}><option value="">All accounts</option>{accounts.map((account) => <option value={account.id} key={account.id}>{account.display_name}</option>)}</select><input className="fi-date-filter" type="date" aria-label="Findings from date" value={startDate} onChange={(e) => setStartDate(e.target.value)} /><input className="fi-date-filter" type="date" aria-label="Findings through date" value={endDate} onChange={(e) => setEndDate(e.target.value)} /></div></div>
    <div className="fi-layout"><section className="documents-panel fi-list" aria-label="Financial findings">{loading ? <div className="state-panel"><LoaderCircle className="spin" /><strong>Loading findings</strong></div> : items.length ? items.map((item) => <button className={`fi-item ${selected?.id === item.id ? 'selected' : ''}`} key={item.id} onClick={() => void openFinding(item)}><span className={`fi-severity severity-${item.severity.toLowerCase()}`}>{item.severity}</span><strong>{item.title}</strong><span>{item.type.replaceAll('_', ' ')}</span><small>{item.status} · {new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium' }).format(new Date(item.last_seen_at))}</small></button>) : <div className="state-panel empty-state"><div className="empty-art"><ShieldCheck size={24} /></div><strong>{scan ? 'No findings in this view' : 'No scan results yet'}</strong><span>{scan ? 'Try another status or severity filter, or run checks again.' : 'Run deterministic checks to review unmatched transactions and accounting inconsistencies.'}</span></div>}</section>
      <section className="documents-panel fi-detail">{selected ? <><div className="fi-detail-title"><div><span className={`fi-severity severity-${selected.severity.toLowerCase()}`}>{selected.severity}</span><h2>{selected.title}</h2><p>{selected.type.replaceAll('_', ' ')} · {selected.status}</p></div><button className="icon-button" aria-label="Refresh details" onClick={() => void openFinding(selected)}><RefreshCw size={16} /></button></div><p className="fi-description">{selected.description}</p><div className="fi-rule"><strong>Detection rule</strong><code>{selected.rule_id} · v{selected.rule_version}</code><span>Deterministic detection · {selected.explanation_source === 'AI' ? 'AI explanation' : 'Deterministic explanation'}</span></div>
        {selected.explanation_source === 'AI' && <div className="fi-ai-box"><BrainCircuit size={17} /><div>{Object.entries(selected.explanation).filter(([key]) => key !== 'supporting_record_ids' && key !== 'next_steps').map(([key, value]) => <p key={key}><strong>{key.replaceAll('_', ' ')}:</strong> {String(value)}</p>)}{Array.isArray(selected.explanation.next_steps) && <p><strong>Suggested checks:</strong> {selected.explanation.next_steps.join(' · ')}</p>}</div></div>}
        <div className="fi-section"><h3>Supporting evidence</h3>{selected.evidence?.length ? selected.evidence.map((ev) => <article className="fi-evidence" key={ev.id}><div><strong>{ev.source_type}</strong><code>{ev.source_id}</code>{ev.field_name && <small>{ev.field_name}</small>}</div><span className={ev.available ? 'available' : 'unavailable'}>{ev.available ? 'Source available' : 'Source unavailable · saved snapshot'}</span><pre>{JSON.stringify(ev.snapshot, null, 2)}</pre></article>) : <p>No evidence references were returned.</p>}</div>
        <div className="fi-section"><h3>Related record IDs</h3><div className="fi-records">{selected.related_records.map((r) => <span key={`${r.source_type}:${r.source_id}`}><strong>{r.source_type}</strong><code>{r.source_id}</code></span>)}</div></div>
        <div className="fi-section"><h3>Investigation history</h3>{selected.history?.length ? selected.history.map((h) => <div className="fi-history" key={h.id}><strong>{h.action.replaceAll('_', ' ')}</strong><small>{h.previous_status || '—'} → {h.new_status || '—'} · {timestamp(h.created_at)}</small>{h.explanation && <p>{h.explanation}</p>}</div>) : <p>History will appear as team members investigate this finding.</p>}</div>
        <div className="fi-actions"><label>Investigation note / resolution reason<textarea value={note} onChange={(e) => setNote(e.target.value)} rows={3} placeholder="Record what you checked and why…" /></label><div className="fi-assignment"><label htmlFor="fi-assignee">Assign to company member</label><select id="fi-assignee" value={assignedUserId || selected.assigned_user_id || ''} onChange={(e) => setAssignedUserId(e.target.value)}><option value="">Unassigned</option>{members.map((member) => <option key={member.user_id} value={member.user_id}>{member.full_name} · {member.role}</option>)}</select><button className="button button-secondary" disabled={busy || !(assignedUserId || selected.assigned_user_id)} onClick={() => void act('ASSIGN')}>Save assignment</button></div><div className="fi-action-buttons">{selected.status === 'OPEN' && <button className="button button-secondary" disabled={busy} onClick={() => void act('INVESTIGATE')}>Start investigation</button>}{selected.status === 'INVESTIGATING' && <button className="button button-secondary" disabled={busy} onClick={() => void act('INVESTIGATE')}>Save investigation update</button>}{['OPEN', 'INVESTIGATING'].includes(selected.status) && <><button className="button button-primary" disabled={busy} onClick={() => void act('RESOLVE')}>Resolve</button><button className="button button-secondary" disabled={busy} onClick={() => void act('DISMISS')}>Dismiss</button></>}{['RESOLVED', 'DISMISSED'].includes(selected.status) && <button className="button button-secondary" disabled={busy} onClick={() => void act('REOPEN')}>Reopen</button>}<button className="button button-secondary" disabled={busy || !note.trim()} onClick={() => void act('NOTE')}>Add note</button><button className="button button-secondary" disabled={busy} onClick={() => void explainWithAi()}><BrainCircuit size={15} />Explain with AI</button></div><small>AI explanation is optional and cannot change finding status, severity or accounting records.</small></div>
      </> : <div className="state-panel empty-state"><div className="empty-art"><CircleAlert size={24} /></div><strong>Select a finding</strong><span>Its source evidence and human investigation history will appear here.</span></div>}</section></div>
  </section>
}
