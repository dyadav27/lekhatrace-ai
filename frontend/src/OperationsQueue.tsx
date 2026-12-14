import { useCallback, useEffect, useState } from 'react'
import { Bell, ExternalLink, RefreshCw } from 'lucide-react'

type WorkItem = { id: string; work_type: string; title: string; explanation: string; priority: string; priority_reason: string; status: string; assigned_user_id: string | null; created_at: string; source_references: { source_type: string; source_id: string }[] }
type Detail = WorkItem & { investigation: { relationships: { source_type: string; source_id: string; status?: string; label?: string }[] }; history: { action: string; details: Record<string, string>; created_at: string }[] }
type Notice = { id: string; title: string; navigation_path: string; read_at: string | null; work_item_id: string | null }
type Assignee = { id: string; name: string; role: string }
type Props = { api: (path: string, init?: RequestInit) => Promise<Response>; onReview: (documentId: string) => void }
function label(value: string) { return value.toLowerCase().replaceAll('_', ' ').replace(/\b\w/g, (letter) => letter.toUpperCase()) }

export function OperationsQueue({ api, onReview }: Props) {
  const [items, setItems] = useState<WorkItem[]>([])
  const [counts, setCounts] = useState<Record<string, number>>({})
  const [notices, setNotices] = useState<Notice[]>([])
  const [assignees, setAssignees] = useState<Assignee[]>([])
  const [worker, setWorker] = useState<{ worker_seen?: boolean; latest_run?: { status: string; completed_at: string | null } | null; pending_events?: number }>({})
  const [canManage, setCanManage] = useState(false)
  const [detail, setDetail] = useState<Detail | null>(null)
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const refresh = useCallback(async () => {
    try {
      const [overviewResponse, itemsResponse, notificationsResponse, workerResponse, assigneeResponse] = await Promise.all([
        api('/operations/overview'), api('/operations/work-items?limit=30'),
        api('/operations/notifications?limit=10'), api('/operations/worker/health'), api('/operations/assignees'),
      ])
      const [overview, work, notificationData, health, assigneeData] = await Promise.all([
        overviewResponse.json(), itemsResponse.json(), notificationsResponse.json(), workerResponse.json(), assigneeResponse.json(),
      ])
      for (const [response, body] of [[overviewResponse, overview], [itemsResponse, work], [notificationsResponse, notificationData], [workerResponse, health], [assigneeResponse, assigneeData]] as const) {
        if (!response.ok) throw new Error(body.detail || 'Could not load operations data.')
      }
      setCounts(overview); setCanManage(Boolean(overview.can_manage)); setItems(work.items || []); setNotices(notificationData.items || []); setWorker(health); setAssignees(assigneeData.items || [])
      setError('')
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not load operations data.') }
  }, [api])
  useEffect(() => { const timer = window.setTimeout(() => { void refresh() }, 0); return () => window.clearTimeout(timer) }, [refresh])
  const openItem = useCallback(async (id: string) => {
    setBusy(id)
    try {
      const response = await api(`/operations/work-items/${id}`); const body = await response.json()
      if (!response.ok) throw new Error(body.detail || 'Could not open work item.')
      setDetail(body)
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not open work item.') }
    finally { setBusy('') }
  }, [api])
  useEffect(() => {
    const workItemId = new URLSearchParams(window.location.search).get('work_item')
    if (!workItemId) return
    const timer = window.setTimeout(() => { void openItem(workItemId) }, 0)
    return () => window.clearTimeout(timer)
  }, [openItem])
  async function update(id: string, body: Record<string, string | null>) {
    setBusy(id)
    try {
      const response = await api(`/operations/work-items/${id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
      const result = await response.json(); if (!response.ok) throw new Error(result.detail || 'Could not update work item.')
      if ('note' in body) setNote('')
      await refresh(); if (detail?.id === id) await openItem(id)
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not update work item.') }
    finally { setBusy('') }
  }
  async function markRead(id: string) {
    const response = await api(`/operations/notifications/${id}/read`, { method: 'POST' })
    if (response.ok) await refresh()
  }
  function workspacePath(type: string) {
    if (type.includes('BANK')) return '/app/banking'
    if (type.includes('GST')) return '/app/gst-reconciliation'
    if (type.includes('VOUCHER') || type.includes('CLASSIFICATION')) return '/app/accounting'
    if (type.includes('FINANCIAL')) return '/app/financial-intelligence'
    return '/app/invoices'
  }
  return <section className="operations-queue documents-panel">
    <div className="workflow-list-head"><div><h2>Financial operations</h2><span>Deterministic monitoring queue and in-app notices</span></div><button className="button button-secondary compact-button" onClick={() => void refresh()}><RefreshCw size={15} /> Refresh</button></div>
    {error && <div role="alert" className="workflow-notice error">{error}</div>}
    <div className="operations-metrics">{[['Open items', counts.open], ['Critical', counts.critical], ['High priority', counts.high], ['Unread notices', counts.unread_notifications]].map(([name, value]) => <article key={name}><span>{name}</span><strong>{value ?? '—'}</strong></article>)}</div>
    <p className="operations-worker">Worker: {worker.latest_run ? `${label(worker.latest_run.status)} · ${worker.latest_run.completed_at ? new Date(worker.latest_run.completed_at).toLocaleString() : 'running'}` : 'No run recorded'} · Pending events: {worker.pending_events ?? '—'}</p>
    <div className="operations-columns"><section><h3>Priority queue</h3>{items.length ? items.map((item) => <button key={item.id} className="operations-item" onClick={() => void openItem(item.id)}><span><strong>{item.title}</strong><small>{label(item.work_type)} · {label(item.status)} · {new Date(item.created_at).toLocaleDateString()}</small><small>{item.priority_reason}</small></span><span className={`status-pill status-${item.priority.toLowerCase()}`}>{label(item.priority)}</span></button>) : <div className="state-panel empty-state"><strong>No operational work items</strong><span>Monitoring has not identified outstanding work.</span></div>}</section>
      <section><h3><Bell size={15} /> Notifications</h3>{notices.length ? notices.map((notice) => <article className="operations-notice" key={notice.id}><a href={notice.navigation_path}>{notice.title}<ExternalLink size={13} /></a>{!notice.read_at && <button className="button button-secondary compact-button" onClick={() => void markRead(notice.id)}>Mark read</button>}</article>) : <div className="state-panel empty-state"><span>No notifications.</span></div>}</section></div>
    {detail && <aside className="operations-detail" aria-label="Work item details"><div><p className="eyebrow">{label(detail.work_type)} · {label(detail.priority)}</p><h3>{detail.title}</h3><p>{detail.explanation}</p><small>{detail.priority_reason}</small></div><ul>{detail.investigation.relationships.map((ref) => <li key={`${ref.source_type}-${ref.source_id}`}><strong>{label(ref.source_type)}</strong> {ref.label || ref.source_id} {ref.status ? `· ${label(ref.status)}` : ''}</li>)}</ul><div className="operations-controls"><label>Priority<select value={detail.priority} disabled={!canManage || !['OPEN', 'IN_PROGRESS', 'WAITING_FOR_REVIEW', 'BLOCKED'].includes(detail.status)} onChange={(event) => void update(detail.id, { priority: event.target.value })}><option>CRITICAL</option><option>HIGH</option><option>MEDIUM</option><option>LOW</option></select></label><label>Assignee<select value={detail.assigned_user_id || ''} disabled={!canManage || !['OPEN', 'IN_PROGRESS', 'WAITING_FOR_REVIEW', 'BLOCKED'].includes(detail.status)} onChange={(event) => void update(detail.id, { assigned_user_id: event.target.value || null })}><option value="">Unassigned</option>{assignees.map((user) => <option key={user.id} value={user.id}>{user.name} · {label(user.role)}</option>)}</select></label><label>Investigation note<textarea value={note} maxLength={1000} onChange={(event) => setNote(event.target.value)} /></label><button className="button button-secondary" disabled={!canManage || !note.trim() || busy === detail.id} onClick={() => void update(detail.id, { note: note.trim() })}>Add note</button></div>{detail.history.some((entry) => entry.details.note) && <section className="operations-notes"><h4>Notes and decisions</h4>{detail.history.filter((entry) => entry.details.note).map((entry) => <p key={`${entry.action}-${entry.created_at}`}>{entry.details.note}<small>{new Date(entry.created_at).toLocaleString()}</small></p>)}</section>}<div className="workflow-actions"><button className="button button-secondary" onClick={() => { const doc = detail.investigation.relationships.find((ref) => ref.source_type === 'Document'); if (doc) onReview(doc.source_id); else window.location.assign(workspacePath(detail.work_type)) }}>Open existing workspace</button>{canManage && ['OPEN', 'IN_PROGRESS', 'WAITING_FOR_REVIEW', 'BLOCKED'].includes(detail.status) && <><button className="button button-secondary" disabled={busy === detail.id} onClick={() => void update(detail.id, { status: 'IN_PROGRESS' })}>Start work</button><button className="button button-primary" disabled={busy === detail.id} onClick={() => void update(detail.id, { status: 'RESOLVED', resolution_details: 'Resolved by an authorized reviewer in the linked workspace.' })}>Mark resolved</button><button className="button button-secondary" disabled={busy === detail.id} onClick={() => void update(detail.id, { status: 'DISMISSED', resolution_details: 'Dismissed by an authorized reviewer.' })}>Dismiss</button></>}</div></aside>}
  </section>
}
