import { useMemo, useState } from 'react'
import { AlertCircle, ArrowLeft, ArrowRight, BookOpenCheck, Check, CircleCheck, ExternalLink, FileText, LoaderCircle, ShieldCheck, Sparkles, ThumbsDown, ThumbsUp } from 'lucide-react'
import './AccountingReview.css'

type InboxItem = { document_id: string; filename: string; invoice_number: string | null; supplier_name: string | null; invoice_date: string | null; grand_total: string | null; status: string }
type Api = (path: string, init?: RequestInit) => Promise<Response>
type Account = { id: string; code: string; name: string }
type Classification = { account_id: string | null; account_code: string | null; account_name: string | null; explanation: string; evidence: { page_number?: number | null; source_text?: string | null }; confidence: string | null; source: 'AI' | 'DETERMINISTIC' | 'INSUFFICIENT_EVIDENCE'; provider: string | null; model: string | null; status: string; decision?: string | null; decision_source?: string | null; decision_account_id: string | null; decision_account_code: string | null; decision_account_name: string | null }
type Proposal = {
  invoice: { id: string; document_id: string; invoice_number: string; invoice_date: string; supplier_name: string; supplier_gstin: string | null; total_amount: string; taxable_amount: string }
  vendor_match: { status: string; vendor_id: string | null; vendor_name: string | null; confidence: string; reason: string }
  vendors: { id: string; legal_name: string; gstin: string | null }[]
  expense_accounts: Account[]
  classifications: { source_invoice_line_id: string | null; line_number: number; description: string; taxable_amount: string; cgst_amount: string; sgst_amount: string; igst_amount: string; line_total: string; evidence: { page_number?: number | null; source_text?: string | null }; suggestion: { account_id: string | null; account_code: string | null; account_name: string | null; confidence: string; reason: string }; classification: Classification | null }[]
  gst: { taxable_amount: string; cgst: string; sgst: string; igst: string; cess: string; other_charges: string; discount: string; round_off: string; total: string; gstr2b_matched: boolean }
  warnings: { code: string; message: string }[]
  existing_voucher_id: string | null
}
type Voucher = { id: string; invoice_id: string; invoice_number: string; vendor_id: string | null; voucher_number: string; voucher_date: string; narration: string; status: string; gst_treatment: string; total_debit: string; total_credit: string; balanced: boolean; evidence_url: string | null; lines: { id: string; account_code: string; account_name: string; debit_amount: string; credit_amount: string; description: string; classification_reason: string; source_evidence: { page_number?: number | null; source_text?: string | null } }[]; decisions: { decision: string; comments: string | null; decided_at: string }[] }

function errorMessage(body: unknown) {
  if (body && typeof body === 'object' && 'message' in body && typeof body.message === 'string') return body.message
  if (body && typeof body === 'object' && 'detail' in body && typeof body.detail === 'string') return body.detail
  return 'Accounting request failed.'
}
function amount(value: string | number | null | undefined) {
  const n = Number(value)
  return Number.isFinite(n) ? new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR' }).format(n) : '—'
}

export function AccountingReview({ items, api, onBack, onReview }: { items: InboxItem[]; api: Api; onBack: () => void; onReview: (documentId: string) => void }) {
  const reviewed = useMemo(() => items.filter((item) => item.status === 'REVIEWED'), [items])
  const [documentId, setDocumentId] = useState('')
  const [proposal, setProposal] = useState<Proposal | null>(null)
  const [voucher, setVoucher] = useState<Voucher | null>(null)
  const [vendorId, setVendorId] = useState('')
  const [accountMappings, setAccountMappings] = useState<Record<string, string>>({})
  const [gstTreatment, setGstTreatment] = useState<'UNASSESSED' | 'ELIGIBLE' | 'INELIGIBLE'>('UNASSESSED')
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [classifying, setClassifying] = useState(false)

  async function readJson(response: Response) {
    const body = await response.json()
    if (!response.ok) throw new Error(errorMessage(body))
    return body
  }
  async function loadDocument(id: string) {
    setDocumentId(id); setLoading(true); setError(''); setNotice(''); setProposal(null); setVoucher(null)
    try {
      const next = await readJson(await api(`/accounting/documents/${id}/proposal`)) as Proposal
      setProposal(next)
      setVendorId(next.vendor_match.status === 'EXACT' ? next.vendor_match.vendor_id || '' : '')
      setAccountMappings(Object.fromEntries(next.classifications.map((line) => [line.source_invoice_line_id || 'invoice', line.classification ? (line.classification.decision_account_id || line.classification.account_id || '') : (line.suggestion.account_id || '')])))
      if (next.classifications.some((line) => line.source_invoice_line_id)) await recommend(next)
      if (next.existing_voucher_id) {
        const existing = await readJson(await api(`/accounting/vouchers/${next.existing_voucher_id}`)) as Voucher
        setVoucher(existing); setVendorId(existing.vendor_id || '')
      }
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not load accounting suggestions.') }
    finally { setLoading(false) }
  }
  async function recommend(base = proposal) {
    if (!base) return
    setClassifying(true)
    try {
      const result = await readJson(await api(`/accounting/invoices/${base.invoice.id}/classifications/recommend`, { method: 'POST' })) as { items: (Classification & { invoice_line_id: string })[] }
      const byLine = new Map(result.items.map((item) => [item.invoice_line_id, item]))
      setProposal((current) => current && current.invoice.id === base.invoice.id ? { ...current, classifications: current.classifications.map((line) => {
        const value = line.source_invoice_line_id ? byLine.get(line.source_invoice_line_id) : undefined
        return value ? { ...line, classification: value } : line
      }) } : current)
      setAccountMappings((current) => {
        const updated = { ...current }
        for (const item of result.items) updated[item.invoice_line_id] = item.decision_account_id || item.account_id || ''
        return updated
      })
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Classification suggestions could not be loaded.') }
    finally { setClassifying(false) }
  }
  async function decideClassification(lineId: string, decision: 'ACCEPTED' | 'REJECTED' | 'MANUAL_OVERRIDE', accountId?: string) {
    if (!proposal) return
    setSaving(true); setError('')
    try {
      const value = await readJson(await api(`/accounting/invoices/${proposal.invoice.id}/lines/${lineId}/classification-decision`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ decision, account_id: accountId || null }),
      })) as Classification
      setProposal((current) => current ? { ...current, classifications: current.classifications.map((line) => line.source_invoice_line_id === lineId ? { ...line, classification: value } : line) } : current)
      setAccountMappings((current) => ({ ...current, [lineId]: value.decision === 'REJECTED' ? '' : (value.decision_account_id || value.account_id || '') }))
      setNotice(`Classification ${decision.toLowerCase().replace('_', ' ')} recorded in review history.`)
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Classification decision could not be saved.') }
    finally { setSaving(false) }
  }
  async function generate() {
    if (!proposal) return
    setSaving(true); setError(''); setNotice('')
    try {
      const body = await readJson(await api(`/accounting/invoices/${proposal.invoice.id}/draft`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ vendor_id: vendorId || null, account_mappings: accountMappings, gst_treatment: gstTreatment }),
      })) as Voucher
      setVoucher(body); setNotice('Balanced purchase voucher draft created. It has not been posted to the ledger.')
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Draft voucher could not be generated.') }
    finally { setSaving(false) }
  }
  async function decide(decision: 'APPROVED' | 'REJECTED') {
    if (!voucher) return
    setSaving(true); setError(''); setNotice('')
    try {
      setVoucher(await readJson(await api(`/accounting/vouchers/${voucher.id}/decision`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ decision }),
      })) as Voucher)
      setNotice(decision === 'APPROVED' ? 'Draft approved. Ledger posting remains a separate action.' : 'Draft rejected and recorded for audit.')
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Decision could not be saved.') }
    finally { setSaving(false) }
  }

  const selected = reviewed.find((item) => item.document_id === documentId)
  return <section className="accounting-page">
    <div className="accounting-heading"><div><button className="accounting-back" onClick={documentId ? () => { setDocumentId(''); setProposal(null); setVoucher(null); setError('') } : onBack}><ArrowLeft size={16} />{documentId ? 'Back to invoice queue' : 'Back to workspace'}</button><p className="eyebrow">ACCOUNTING INTELLIGENCE</p><h1>{documentId ? proposal?.invoice.invoice_number || selected?.invoice_number || 'Preparing voucher review' : 'Draft voucher review'}</h1><p>Review vendor identification, purchase classification and GST treatment before approval.</p></div><span className="accounting-status"><ShieldCheck size={16} />No automatic posting</span></div>
    {error && <div className="accounting-alert error"><AlertCircle size={17} />{error}</div>}
    {notice && <div className="accounting-alert success"><Check size={17} />{notice}</div>}
    {!documentId ? <div className="accounting-queue"><div className="accounting-section-title"><div><h2>Reviewed invoices</h2><p>Only invoices that completed extraction review can enter accounting classification.</p></div><span>{reviewed.length} ready</span></div>{reviewed.length ? reviewed.map((item) => <button className="accounting-invoice-row" key={item.document_id} onClick={() => void loadDocument(item.document_id)}><span className="accounting-file-icon"><FileText size={18} /></span><span className="accounting-invoice-main"><strong>{item.invoice_number || item.filename}</strong><small>{item.supplier_name || 'Supplier not identified'} · {item.filename}</small></span><span className="accounting-invoice-total">{amount(item.grand_total)}</span><ArrowRight size={18} /></button>) : <div className="accounting-empty"><BookOpenCheck size={25} /><strong>No reviewed invoices yet</strong><span>Complete invoice evidence review before preparing an accounting draft.</span><button className="button button-secondary" onClick={onBack}>Open invoice inbox</button></div>}</div> : loading || !proposal ? <div className="accounting-loading"><LoaderCircle className="spin" /> Loading company-scoped accounting suggestions…</div> : <>
      <div className="accounting-invoice-summary"><div><span>SUPPLIER</span><strong>{proposal.invoice.supplier_name}</strong><small>{proposal.invoice.supplier_gstin || 'GSTIN not available'}</small></div><div><span>INVOICE DATE</span><strong>{proposal.invoice.invoice_date}</strong></div><div><span>TAXABLE VALUE</span><strong>{amount(proposal.invoice.taxable_amount)}</strong></div><div><span>INVOICE TOTAL</span><strong>{amount(proposal.invoice.total_amount)}</strong></div><button className="button button-secondary" onClick={() => onReview(documentId)}><ExternalLink size={15} />Invoice evidence</button></div>
      {proposal.existing_voucher_id && voucher && <div className="accounting-draft-banner"><CircleCheck size={18} /><span>Idempotent draft already exists: <strong>{voucher.voucher_number}</strong> · {voucher.status}</span></div>}
      {!voucher && <>
        <section className="accounting-card"><div className="accounting-card-title"><div className="accounting-icon"><Sparkles size={18} /></div><div><h2>Vendor identification</h2><p>Matching uses GSTIN first, then normalized names and conservative name similarity.</p></div><span className={`match-pill match-${proposal.vendor_match.status.toLowerCase()}`}>{proposal.vendor_match.status} · {Math.round(Number(proposal.vendor_match.confidence) * 100)}%</span></div><p className="match-reason">{proposal.vendor_match.reason}</p><label className="accounting-input-label">Confirm an existing company vendor<select value={vendorId} onChange={(event) => setVendorId(event.target.value)}><option value="">Unresolved — choose a vendor</option>{proposal.vendors.map((vendor) => <option key={vendor.id} value={vendor.id}>{vendor.legal_name}{vendor.gstin ? ` · ${vendor.gstin}` : ''}</option>)}</select></label>{!vendorId && <p className="accounting-warning">A vendor must be selected before approval. No vendor is created automatically.</p>}</section>
        <section className="accounting-card"><div className="accounting-card-title"><div className="accounting-icon"><BookOpenCheck size={18} /></div><div><h2>Purchase classification</h2><p>Invoice line recommendations are evidence-grounded proposals. Human decisions are required.</p></div><button className="button button-secondary" disabled={classifying || saving} onClick={() => void recommend()}>{classifying ? 'Classifying…' : 'Retry recommendations'}</button></div><div className="classification-list">{proposal.classifications.map((line) => { const key = line.source_invoice_line_id || 'invoice'; const classification = line.classification; const selectedAccount = classification?.decision_account_id || classification?.account_id; const sourceLabel = classification?.source === 'AI' ? 'AI recommendation' : classification?.source === 'DETERMINISTIC' ? 'Deterministic fallback' : classification?.source === 'INSUFFICIENT_EVIDENCE' ? 'Insufficient evidence' : 'Not classified'; return <article className="classification-row" key={key}><div className="classification-description"><strong>{line.description}</strong><small>{sourceLabel}: {classification?.account_code ? `${classification.account_code} ${classification.account_name}` : 'No account recommended'} · {classification?.confidence ? `${Math.round(Number(classification.confidence) * 100)}% confidence` : 'confidence unavailable'}</small><small>{classification?.explanation || 'Classification has not run yet.'}</small><small>Source: {classification?.source || 'not classified'}{classification?.provider ? ` · ${classification.provider}${classification.model ? ` / ${classification.model}` : ''}` : ''} · Status: {classification?.status || 'PENDING'}</small>{classification?.evidence?.source_text && <button className="evidence-jump" onClick={() => onReview(documentId)}>Page {classification.evidence.page_number || 1} · “{classification.evidence.source_text}” <ExternalLink size={13} /></button>}{line.evidence.source_text && !classification?.evidence?.source_text && <button className="evidence-jump" onClick={() => onReview(documentId)}>Page {line.evidence.page_number || 1} · “{line.evidence.source_text}” <ExternalLink size={13} /></button>}{classification?.status && ['ACCEPTED', 'REJECTED', 'MANUAL_OVERRIDE'].includes(classification.status) && <small>Human decision: {classification.status.replace('_', ' ')}{classification.decision_account_name ? ` · ${classification.decision_account_code} ${classification.decision_account_name}` : ''}</small>}</div><div className="classification-controls"><label className="accounting-input-label">Expense account<select value={accountMappings[key] || ''} onChange={(event) => setAccountMappings((current) => ({ ...current, [key]: event.target.value }))}><option value="">Choose account</option>{proposal.expense_accounts.map((account) => <option key={account.id} value={account.id}>{account.code} · {account.name}</option>)}</select></label>{line.source_invoice_line_id && <div className="classification-actions"><button disabled={saving || classifying || !classification?.account_id} onClick={() => void decideClassification(line.source_invoice_line_id!, 'ACCEPTED')}>Accept</button><button disabled={saving || classifying} onClick={() => void decideClassification(line.source_invoice_line_id!, 'REJECTED')}>Reject</button><button disabled={saving || classifying || !accountMappings[key] || accountMappings[key] === selectedAccount} onClick={() => void decideClassification(line.source_invoice_line_id!, 'MANUAL_OVERRIDE', accountMappings[key])}>Save override</button></div>}</div></article> })}</div></section>
        <section className="accounting-card"><div className="accounting-card-title"><div className="accounting-icon"><ShieldCheck size={18} /></div><div><h2>GST treatment</h2><p>Tax is recognized separately from any GSTR-2B reconciliation or input credit claim.</p></div></div><div className="gst-grid">{[['Taxable value', proposal.gst.taxable_amount], ['CGST', proposal.gst.cgst], ['SGST', proposal.gst.sgst], ['IGST', proposal.gst.igst], ['Cess', proposal.gst.cess], ['Other charges', proposal.gst.other_charges], ['Discount', proposal.gst.discount], ['Round off', proposal.gst.round_off]].map(([label, value]) => <div key={label}><span>{label}</span><strong>{amount(value)}</strong></div>)}</div><label className="accounting-input-label">Input GST eligibility assessment<select value={gstTreatment} onChange={(event) => setGstTreatment(event.target.value as typeof gstTreatment)}><option value="UNASSESSED">Not assessed</option><option value="ELIGIBLE">Eligible — human confirmed</option><option value="INELIGIBLE">Ineligible — expense treatment</option></select></label><p className="gstr-note">GSTR-2B: {proposal.gst.gstr2b_matched ? 'matching supplier invoice found' : 'no matching record found'} · This affects reconciliation follow-up only, not purchase recognition.</p></section>
        {proposal.warnings.length > 0 && <section className="accounting-warnings"><h2><AlertCircle size={17} />Review warnings</h2>{proposal.warnings.map((warning) => <p key={warning.code}><strong>{warning.code.replaceAll('_', ' ')}</strong> · {warning.message}</p>)}</section>}
        <div className="accounting-actions"><span>Generation creates a balanced draft only. Approval does not post to the ledger.</span><button className="button button-primary" disabled={saving} onClick={() => void generate()}>{saving ? <LoaderCircle className="spin" size={16} /> : <Sparkles size={16} />}Generate draft voucher</button></div>
      </>}
      {voucher && <div className="voucher-review"><section className="accounting-card"><div className="accounting-card-title"><div><p className="eyebrow">PURCHASE VOUCHER</p><h2>{voucher.voucher_number}</h2><p>{voucher.narration} · {voucher.voucher_date}</p></div><span className={`match-pill match-${voucher.status.toLowerCase()}`}>{voucher.status}</span></div><div className="voucher-table"><div className="voucher-table-head"><span>ACCOUNT / SOURCE</span><span>DEBIT</span><span>CREDIT</span></div>{voucher.lines.map((line) => <div className="voucher-table-row" key={line.id}><div><strong>{line.account_code} · {line.account_name}</strong><small>{line.description} · {line.classification_reason}</small>{line.source_evidence.source_text && <button className="evidence-jump" onClick={() => onReview(documentId)}>Page {line.source_evidence.page_number || 1} · {line.source_evidence.source_text} <ExternalLink size={13} /></button>}</div><span>{Number(line.debit_amount) ? amount(line.debit_amount) : '—'}</span><span>{Number(line.credit_amount) ? amount(line.credit_amount) : '—'}</span></div>)}<div className="voucher-total"><strong>{voucher.balanced ? 'Balanced' : 'Out of balance'} · {voucher.gst_treatment === 'ELIGIBLE' ? 'ITC human confirmed' : 'GST expensed'}</strong><strong>{amount(voucher.total_debit)}</strong><strong>{amount(voucher.total_credit)}</strong></div></div></section>{voucher.decisions.map((decision, index) => <div className="accounting-draft-banner" key={`${decision.decided_at}-${index}`}><CircleCheck size={18} /><span>{decision.decision} · {decision.decided_at}</span></div>)}{voucher.status === 'PROPOSED' && <div className="accounting-actions"><span>Approval records a decision and retains this as an unposted voucher.</span><div><button className="button button-secondary" disabled={saving} onClick={() => void decide('REJECTED')}><ThumbsDown size={16} />Reject draft</button><button className="button button-primary" disabled={saving || !vendorId || !voucher.balanced} onClick={() => void decide('APPROVED')}><ThumbsUp size={16} />Approve draft</button></div></div>}{voucher.status !== 'PROPOSED' && <p className="approved-note"><Check size={16} />This voucher is {voucher.status.toLowerCase()}; ledger posting remains a separate controlled workflow.</p>}</div>}
    </>}
  </section>
}
