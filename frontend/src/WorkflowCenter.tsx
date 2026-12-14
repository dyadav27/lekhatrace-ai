import { useCallback, useEffect, useState } from 'react'
import { ArrowRight, CheckCircle2, Clock3, LoaderCircle, RefreshCw, ShieldCheck, XCircle } from 'lucide-react'
import { OperationsQueue } from './OperationsQueue'
import './WorkflowCenter.css'

type Step = { id: string; key: string; name: string; status: string; attempt: number; outputs: Record<string, unknown>; explanation: string | null; message: string | null; requires_human: boolean; created_at: string; finished_at: string | null }
type Workflow = { id: string; document_id: string; invoice_id: string | null; invoice_number: string | null; vendor_name: string | null; original_filename: string | null; voucher_id: string | null; status: string; current_step: string; message: string | null; updated_at: string; steps: Step[] }
type Props = { api: (path: string, init?: RequestInit) => Promise<Response>; onReview: (documentId: string) => void }
type AgentTask = { id: string; task_key: string; agent_name: string; agent_version: string; status: string; dependencies: string[]; retry_count: number; error_category: string | null }
type AgentArtifact = { id: string; artifact_type: string; source_agent: string; agent_version: string; provider?: string | null; model?: string | null; payload: { interpretations?: string[]; missing_information?: string[]; recommendations?: Array<Record<string, unknown>>; confidence_dimensions?: Record<string, string>; validation_status?: string }; evidence_references: Array<Record<string, unknown>> }

function label(value: string) { return value.toLowerCase().replaceAll('_', ' ').replace(/\b\w/g, (letter) => letter.toUpperCase()) }

export function WorkflowCenter({ api, onReview }: Props) {
  const [items, setItems] = useState<Workflow[]>([])
  const [summary, setSummary] = useState<Record<string, number>>({})
  const [selected, setSelected] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [loading, setLoading] = useState(true)
  const [agentTasks, setAgentTasks] = useState<AgentTask[]>([])
  const [agentArtifacts, setAgentArtifacts] = useState<AgentArtifact[]>([])
  const refresh = useCallback(async () => {
    try {
      const [listResponse, summaryResponse] = await Promise.all([api('/workflows?limit=100'), api('/workflows/summary')])
      const list = await listResponse.json(); const counts = await summaryResponse.json()
      if (!listResponse.ok) throw new Error(list.detail || 'Could not load workflows.')
      if (!summaryResponse.ok) throw new Error(counts.detail || 'Could not load workflow summary.')
      setItems(list.items || []); setSummary(counts)
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not load workflows.') }
    finally { setLoading(false) }
  }, [api])
  useEffect(() => {
    const timer = window.setTimeout(() => { void refresh() }, 0)
    return () => window.clearTimeout(timer)
  }, [refresh])
  const detail = items.find((row) => row.id === selected) || null
  useEffect(() => {
    if (!selected) return
    let active = true
    void (async () => {
      try {
        const response = await api(`/workflows/${selected}/agents`); const body = await response.json()
        if (!response.ok) throw new Error(body.detail || 'Could not load agent tasks.')
        const tasks: AgentTask[] = body.items || []; const artifacts: AgentArtifact[] = []
        for (const task of tasks) {
          const artifactResponse = await api(`/agents/tasks/${task.id}/artifacts`); const artifactBody = await artifactResponse.json()
          if (artifactResponse.ok) artifacts.push(...(artifactBody.items || []))
        }
        if (active) { setAgentTasks(tasks); setAgentArtifacts(artifacts) }
      } catch (cause) { if (active) setError(cause instanceof Error ? cause.message : 'Could not load agent results.') }
    })()
    return () => { active = false }
  }, [api, selected])
  async function runAgents(id: string) {
    setBusy(`agents-${id}`); setError(''); setNotice('')
    try {
      const response = await api(`/workflows/${id}/agents/start`, { method: 'POST' }); const body = await response.json()
      if (!response.ok) throw new Error(body.detail || 'Could not run accounting agents.')
      setNotice('Agent proposals saved. Review consequential decisions in their existing workspaces.')
      await refresh()
      const taskResponse = await api(`/workflows/${id}/agents`); const taskBody = await taskResponse.json()
      setAgentTasks(taskBody.items || [])
      for (const task of taskBody.items || []) { const a = await api(`/agents/tasks/${task.id}/artifacts`); const b = await a.json(); if (a.ok) setAgentArtifacts((current) => [...current, ...(b.items || [])]) }
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Agent execution failed.') }
    finally { setBusy('') }
  }
  async function action(id: string, kind: 'resume' | 'retry' | 'cancel') {
    if (kind === 'cancel' && !window.confirm('Cancel this workflow? Existing invoice and accounting records will be preserved.')) return
    setBusy(id); setError(''); setNotice('')
    try {
      const response = await api(`/workflows/${id}/${kind}`, { method: 'POST' }); const body = await response.json()
      if (!response.ok) throw new Error(body.detail || `Could not ${kind} workflow.`)
      setNotice(kind === 'cancel' ? 'Workflow cancelled. Existing invoice and accounting records were preserved.' :
        `Workflow is ${label(body.status)}${body.message ? `: ${body.message}` : '.'}`)
      await refresh()
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Workflow action failed.') }
    finally { setBusy('') }
  }
  return <section className="page-content workflow-center">
    <div className="page-heading"><div><p className="eyebrow">CONTROLLED ORCHESTRATION</p><h1>Agent Review Center</h1><p className="page-subtitle">Follow persisted specialist proposals, source evidence, review gates, and voucher outcomes.</p></div><button className="button button-secondary" onClick={() => void refresh()} disabled={loading}><RefreshCw size={16} /> Refresh</button></div>
    <div className="workflow-metrics">{[['Active', summary.active], ['Awaiting review', summary.awaiting_review], ['Ready for voucher', summary.ready_for_voucher], ['Completed', summary.completed], ['Failed', summary.failed]].map(([name, value]) => <article className="workflow-metric" key={name}><span>{name}</span><strong>{value ?? '—'}</strong></article>)}</div>
    <OperationsQueue api={api} onReview={onReview} />
    {error && <div role="alert" className="workflow-notice error">{error}</div>}{notice && <div role="status" className="workflow-notice">{notice}</div>}
    {loading && !items.length ? <div className="state-panel"><LoaderCircle className="spin" /><strong>Loading workflows</strong></div> : <div className="workflow-layout"><section className="documents-panel workflow-list"><div className="workflow-list-head"><h2>Recent activity</h2><span>{items.length} workflows</span></div>{items.length ? items.map((item) => <button className={`workflow-list-row ${selected === item.id ? 'selected' : ''}`} key={item.id} onClick={() => { setAgentTasks([]); setAgentArtifacts([]); setSelected(item.id) }}><span><strong>{item.invoice_number || item.original_filename || `Document ${item.document_id.slice(0, 8)}`}</strong><small>{item.vendor_name || 'Vendor not identified'} · {label(item.current_step)}{item.voucher_id ? ` · Voucher ${item.voucher_id.slice(0, 8)}` : ''}</small><small>{new Date(item.updated_at).toLocaleString()}</small></span><span className={`status-pill status-${item.status.toLowerCase()}`}>{label(item.status)}</span></button>) : <div className="state-panel empty-state"><ShieldCheck size={24} /><strong>No workflows yet</strong><span>New uploaded invoices start an accounting workflow automatically.</span></div>}</section>
      <section className="documents-panel workflow-detail">{detail ? <><div className="workflow-detail-head"><div><p className="eyebrow">WORKFLOW DETAIL</p><h2>{detail.invoice_id || 'Invoice awaiting review'}</h2><p>{detail.message || `Current step: ${label(detail.current_step)}`}</p></div><span className={`status-pill status-${detail.status.toLowerCase()}`}>{label(detail.status)}</span></div><div className="workflow-links"><button className="button button-secondary compact-button" onClick={() => onReview(detail.document_id)}>Open invoice <ArrowRight size={14} /></button>{detail.invoice_id && <a className="button button-secondary compact-button" href="/app/accounting">Accounting review</a>}<button className="button button-primary compact-button" onClick={() => void runAgents(detail.id)} disabled={busy === `agents-${detail.id}`}>{busy === `agents-${detail.id}` ? 'Analyzing…' : 'Run agent analysis'}</button></div><section className="agent-review-list"><h3>Specialist task timeline</h3>{agentTasks.length ? agentTasks.map((task) => <article key={task.id}><div><strong>{label(task.agent_name)}</strong><small>v{task.agent_version} · Depends on {task.dependencies.map(label).join(', ') || 'none'}</small>{task.error_category && <small>Failure category: {task.error_category}</small>}</div><span className={`status-pill status-${task.status.toLowerCase()}`}>{label(task.status)}</span></article>) : <p>No agent tasks have been persisted for this workflow.</p>}{agentArtifacts.map((artifact) => <article className="agent-artifact" key={artifact.id}><div><strong>{label(artifact.artifact_type)}</strong><small>{label(artifact.source_agent)} · v{artifact.agent_version} · {artifact.provider || 'provider unavailable'}{artifact.model ? ` / ${artifact.model}` : ''} · {artifact.payload.validation_status || 'Validated'} · Evidence {artifact.evidence_references.length}</small>{Object.entries(artifact.payload.confidence_dimensions || {}).map(([dimension, value]) => <small key={dimension}>{label(dimension)}: {label(value)}</small>)}{artifact.payload.interpretations?.map((text) => <p key={text}>{text}</p>)}{artifact.payload.missing_information?.map((text) => <small key={text}>Needs information: {text}</small>)}{artifact.payload.recommendations?.map((item, index) => <small key={`${artifact.id}-${index}`}>{JSON.stringify(item)}</small>)}{artifact.evidence_references.map((evidence, index) => <blockquote key={`${artifact.id}-e-${index}`}>{String(evidence.quote || 'Source record reference')} {evidence.page_number ? `(page ${evidence.page_number})` : ''}</blockquote>)}</div></article>)}</section><ol className="workflow-timeline">{detail.steps.map((step) => <li key={step.id} className={`workflow-step ${step.status.toLowerCase()}`}><span className="workflow-step-icon">{step.status === 'COMPLETED' ? <CheckCircle2 size={17} /> : step.status === 'FAILED' ? <XCircle size={17} /> : <Clock3 size={17} />}</span><div><strong>{step.name}</strong><span className="status-pill">{label(step.status)}</span>{step.explanation && <p>{step.explanation}</p>}{Object.keys(step.outputs || {}).length > 0 && <div className="workflow-output-refs">{Object.entries(step.outputs).map(([key, value]) => <small key={key}>{label(key)}: {Array.isArray(value) ? value.join(', ') || 'None' : String(value ?? 'None')}</small>)}</div>}{step.requires_human && <small>Human action required</small>}<time>{new Date(step.created_at).toLocaleString()}</time></div></li>)}</ol><div className="workflow-actions">{detail.status === 'FAILED' ? <button className="button button-secondary" disabled={busy === detail.id} onClick={() => void action(detail.id, 'retry')}>Retry workflow</button> : !['COMPLETED', 'CANCELLED'].includes(detail.status) && <button className="button button-primary" disabled={busy === detail.id} onClick={() => void action(detail.id, 'resume')}>{busy === detail.id ? 'Working…' : 'Resume after review'}</button>}{!['COMPLETED', 'CANCELLED', 'APPROVED'].includes(detail.status) && <button className="button button-secondary" disabled={busy === detail.id} onClick={() => void action(detail.id, 'cancel')}>Cancel</button>}</div></> : <div className="state-panel empty-state"><strong>Select a workflow</strong><span>Choose a row to inspect its execution history and current review requirements.</span></div>}</section></div>}
  </section>
}
