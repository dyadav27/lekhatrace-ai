import { useCallback, useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { ArrowUpRight, Bot, LoaderCircle, MessageSquarePlus, Send, ShieldCheck } from 'lucide-react'
import './AccountingCopilot.css'

type Api = (path: string, init?: RequestInit) => Promise<Response>
type Conversation = { id: string; title: string; status: string; updated_at: string }
type Message = { id: string; role: 'USER' | 'ASSISTANT'; content: string; metadata: { result?: { tool_name?: string; status?: string; summary?: string; records?: Record<string, unknown>[]; sources?: { type: string; id: string; label: string; route?: string }[]; warnings?: string[] }; sources?: { type: string; id: string; label: string; route?: string }[]; interpretation_mode?: string; explanation_source?: string; warnings?: string[] } }

function errorMessage(data: unknown) {
  if (data && typeof data === 'object' && 'message' in data) return String(data.message)
  if (data && typeof data === 'object' && 'detail' in data) return String(data.detail)
  return 'The copilot request could not be completed.'
}

export function AccountingCopilot({ api }: { api: Api }) {
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [activeId, setActiveId] = useState('')
  const [messages, setMessages] = useState<Message[]>([])
  const [mode, setMode] = useState('DETERMINISTIC')
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const loadConversations = useCallback(async () => {
    const response = await api('/copilot/conversations')
    const body = await response.json()
    if (!response.ok) throw new Error(errorMessage(body))
    setConversations(body.items || [])
  }, [api])

  const loadHistory = useCallback(async (id: string) => {
    setActiveId(id)
    const response = await api(`/copilot/conversations/${encodeURIComponent(id)}`)
    const body = await response.json()
    if (!response.ok) throw new Error(errorMessage(body))
    setMessages(body.items || [])
  }, [api])

  useEffect(() => {
    let alive = true
    void Promise.all([api('/copilot/capabilities').then((response) => response.json()), api('/copilot/conversations').then((response) => response.json())])
      .then(([capabilities, list]) => {
        if (!alive) return
        setMode(capabilities.gemini_interpretation_available ? 'GEMINI_AVAILABLE' : 'DETERMINISTIC')
        setConversations(list.items || [])
      }).catch((reason: unknown) => { if (alive) setError(reason instanceof Error ? reason.message : 'Could not load copilot.') })
    return () => { alive = false }
  }, [api])

  const createConversation = async () => {
    setBusy(true); setError('')
    try {
      const response = await api('/copilot/conversations', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title: 'New conversation' }) })
      const body = await response.json()
      if (!response.ok) throw new Error(errorMessage(body))
      await loadConversations(); await loadHistory(body.id)
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not create a conversation.') }
    finally { setBusy(false) }
  }

  const sendMessage = async (event: FormEvent) => {
    event.preventDefault()
    const content = draft.trim()
    if (!content || busy) return
    setBusy(true); setError('')
    try {
      let id = activeId
      if (!id) {
        const created = await api('/copilot/conversations', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title: content.slice(0, 150) }) })
        const createdBody = await created.json()
        if (!created.ok) throw new Error(errorMessage(createdBody))
        id = createdBody.id; setActiveId(id)
      }
      const response = await api(`/copilot/conversations/${encodeURIComponent(id)}/messages`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ content, client_message_id: crypto.randomUUID() }) })
      const body = await response.json()
      if (!response.ok) throw new Error(errorMessage(body))
      setDraft('')
      await loadHistory(id); await loadConversations()
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not send the message.') }
    finally { setBusy(false) }
  }

  return <section className="copilot-page">
    <header className="page-heading"><div><p className="eyebrow">READ ONLY ACCOUNTING ASSISTANT</p><h1>Accounting copilot</h1><p className="page-subtitle">Ask questions about this company’s invoices, workflows, GST, findings, and posted reports.</p></div><span className="copilot-mode"><Bot size={16} />{mode === 'DETERMINISTIC' ? 'Deterministic mode' : 'Gemini interpretation available'}</span></header>
    <div className="copilot-layout">
      <aside className="copilot-conversations"><button className="button button-secondary copilot-new" onClick={() => void createConversation()} disabled={busy}><MessageSquarePlus size={16} />New conversation</button><h2>Recent conversations</h2>{conversations.map((conversation) => <button key={conversation.id} className={`copilot-conversation ${conversation.id === activeId ? 'selected' : ''}`} onClick={() => void loadHistory(conversation.id)}>{conversation.title}</button>)}{!conversations.length && <p className="copilot-muted">Your conversations will appear here.</p>}</aside>
      <main className="copilot-chat"><div className="copilot-safety"><ShieldCheck size={16} /><span>Read only. Copilot cannot approve vouchers, post journals, or change accounting records.</span></div>
        {error && <div className="alert alert-error" role="alert">{error}</div>}
        <div className="copilot-messages" aria-live="polite">{!messages.length && <div className="copilot-welcome"><Bot size={26} /><h2>What would you like to understand?</h2><p>Answers are grounded in company records. Ask for a period when requesting a financial report.</p><div className="copilot-prompts">{['Which invoices are awaiting review?', 'Show GST mismatches for this month', 'Why are workflows failing?', 'Show profit and loss for this financial year'].map((prompt) => <button key={prompt} onClick={() => setDraft(prompt)}>{prompt}</button>)}</div></div>}
          {messages.map((message) => { const result = message.metadata?.result; const sources = result?.sources || message.metadata?.sources; return <article key={message.id} className={`copilot-message ${message.role.toLowerCase()}`}><div className="copilot-message-label">{message.role === 'USER' ? 'You' : 'LekhaTrace Copilot'}</div><p>{message.content}</p>{message.role === 'ASSISTANT' && <small>{message.metadata?.interpretation_mode || 'DETERMINISTIC'}{message.metadata?.explanation_source ? ` · ${message.metadata.explanation_source}` : ''}</small>}{result && <div className="copilot-result"><strong>{result.summary}</strong>{Boolean(result.records?.length) && <div className="copilot-records">{result.records?.slice(0, 12).map((record, index) => <div className="copilot-record" key={String(record.document_id || record.invoice_id || record.voucher_id || record.finding_id || record.workflow_id || record.reconciliation_id || index)}>{Object.entries(record).filter(([key, value]) => value != null && !['source', 'related_records'].includes(key)).slice(0, 5).map(([key, value]) => <span key={key}><b>{key.replaceAll('_', ' ')}</b>: {typeof value === 'object' ? JSON.stringify(value) : String(value)}</span>)}</div>)}</div>}{result.warnings?.map((warning) => <p className="copilot-warning" key={warning}>{warning}</p>)}</div>}{Boolean(sources?.length) && <div className="copilot-sources">{sources?.slice(0, 8).map((source) => <a key={`${source.type}-${source.id}`} href={source.route || '/app'}>{source.label || source.type}<ArrowUpRight size={14} /></a>)}</div>}</article> })}
        </div>
        <form className="copilot-composer" onSubmit={(event) => void sendMessage(event)}><label htmlFor="copilot-question">Ask a question</label><div><textarea id="copilot-question" value={draft} onChange={(event) => setDraft(event.target.value)} placeholder="For example: Show invoices awaiting review" maxLength={2000} onKeyDown={(event) => { if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); event.currentTarget.form?.requestSubmit() } }} /><button className="button button-primary" type="submit" disabled={busy || !draft.trim()}>{busy ? <LoaderCircle className="spin" size={16} /> : <Send size={16} />}Send</button></div><small>Enter to send · Shift + Enter for a new line · maximum 2,000 characters</small></form>
      </main>
    </div>
  </section>
}
