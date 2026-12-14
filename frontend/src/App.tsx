import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ChangeEvent, DragEvent, FormEvent } from 'react'
import {
  Activity, AlertCircle, ArrowLeft, ArrowRight, ArrowRightLeft, BookOpenCheck, BrainCircuit, Check, ChevronDown,
  Clock3, CloudUpload, FileImage, FileText, History, Landmark, LoaderCircle, LogOut,
  Menu, Plus, RefreshCw, Search, ShieldCheck, Sparkles, Upload, X,
} from 'lucide-react'
import { BrowserRouter, Link, Navigate, useLocation, useNavigate } from 'react-router-dom'
import './App.css'
import './pages/MarketingPages.css'
import { AccountingReview } from './AccountingReview'
import { AccountingCopilot } from './AccountingCopilot'
import { BankReconciliation } from './BankReconciliation'
import { FinancialIntelligence } from './FinancialIntelligence'
import { FinancialReports } from './FinancialReports'
import { GstReconciliation } from './GstReconciliation'
import { InventoryWorkspace } from './InventoryWorkspace'
import { WorkflowCenter } from './WorkflowCenter'
import { CompanySelectionPage, LandingPage, LoginPage, SignupPage } from './pages/MarketingPages'

const API_BASE = (import.meta.env.VITE_API_BASE_URL || '/api/v1').replace(/\/$/, '')
type Company = { id: string; name: string; gstin: string }
type User = { id: string; full_name: string; email: string }
type UploadConfig = { max_file_size_bytes: number; supported_formats: string[]; max_pdf_pages: number; max_image_width: number; max_image_height: number; ocr_engine: string; ai_mode: string; ai_input_mode?: string; external_ai_processing?: boolean }
type Evidence = { page_number: number | null; source_text: string | null; bounding_box: number[] | null; confidence: string; status: string; extraction_method: string }
type Value = { value: unknown; normalized_value?: unknown; confidence: string; raw_source_text?: string | null; evidence: Evidence[]; validation_status: string; manually_corrected: boolean; human_verification_required?: boolean }
type Extraction = Record<string, Value | Value[] | string>
type Processing = { id: string; document_id: string; status: string; engine_name: string | null; error_code?: string | null; error_message?: string | null; extraction: Extraction; pages: { page_number: number; text: string; words: { text: string; bbox: number[]; confidence: number }[]; engine: string }[]; validation: { code: string; field: string; severity: string; message: string }[]; review_history: { id: string; changes: Record<string, unknown>; created_at: string }[] }
type InboxItem = { document_id: string; job_id: string | null; filename: string; mime_type: string; page_count: number; status: string; invoice_number: string | null; supplier_name: string | null; invoice_date: string | null; grand_total: string | null; currency: string; uploaded_at: string }
type Inbox = { items: InboxItem[]; total: number; metrics: Record<string, number> }
type FieldDef = { key: string; label: string; kind?: 'amount' | 'date' | 'boolean' }
const sections: { title: string; fields: FieldDef[] }[] = [
  { title: 'Invoice details', fields: [{ key: 'invoice_number', label: 'Invoice number' }, { key: 'invoice_date', label: 'Invoice date', kind: 'date' }, { key: 'due_date', label: 'Due date', kind: 'date' }, { key: 'document_type', label: 'Document type' }, { key: 'purchase_order_number', label: 'Purchase order' }, { key: 'currency', label: 'Currency' }, { key: 'place_of_supply', label: 'Place of supply' }, { key: 'payment_terms', label: 'Payment terms' }, { key: 'reverse_charge', label: 'Reverse charge', kind: 'boolean' }] },
  { title: 'Supplier', fields: [{ key: 'supplier_name', label: 'Supplier name' }, { key: 'supplier_gstin', label: 'Supplier GSTIN' }, { key: 'supplier_address', label: 'Supplier address' }, { key: 'supplier_state', label: 'Supplier state' }, { key: 'supplier_contact', label: 'Contact details' }] },
  { title: 'Buyer', fields: [{ key: 'buyer_name', label: 'Buyer name' }, { key: 'buyer_gstin', label: 'Buyer GSTIN' }, { key: 'buyer_address', label: 'Buyer address' }, { key: 'buyer_state', label: 'Buyer state' }] },
  { title: 'Financial summary', fields: [{ key: 'subtotal', label: 'Subtotal', kind: 'amount' }, { key: 'taxable_value', label: 'Taxable value', kind: 'amount' }, { key: 'tax_category', label: 'Tax category' }, { key: 'cgst', label: 'CGST', kind: 'amount' }, { key: 'sgst', label: 'SGST', kind: 'amount' }, { key: 'igst', label: 'IGST', kind: 'amount' }, { key: 'cess', label: 'Cess', kind: 'amount' }, { key: 'other_charges', label: 'Other charges', kind: 'amount' }, { key: 'discount', label: 'Discount', kind: 'amount' }, { key: 'round_off', label: 'Round off', kind: 'amount' }, { key: 'grand_total', label: 'Grand total', kind: 'amount' }, { key: 'amount_payable', label: 'Amount payable', kind: 'amount' }] },
]

function message(body: unknown, fallback: string) {
  if (body && typeof body === 'object' && 'message' in body && typeof body.message === 'string') return body.message
  if (body && typeof body === 'object' && 'detail' in body && typeof body.detail === 'string') return body.detail
  return fallback
}
function money(value: unknown, currency = 'INR') {
  if (value === null || value === undefined || value === '') return '—'
  const amount = Number(value)
  if (!Number.isFinite(amount)) return String(value)
  const currencyCode = currency === 'RS' ? 'INR' : currency
  try {
    return new Intl.NumberFormat('en-IN', { style: 'currency', currency: currencyCode, maximumFractionDigits: 2 }).format(amount)
  } catch {
    return new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 2 }).format(amount)
  }
}
function dateLabel(value: string | null | undefined) { return value ? new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium' }).format(new Date(value)) : '—' }
function bytesLabel(bytes: number) { return bytes < 1024 * 1024 ? `${Math.ceil(bytes / 1024)} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB` }
function getField(result: Processing | null, key: string): Value | null {
  const item = result?.extraction[key]
  return item && !Array.isArray(item) && typeof item === 'object' && 'value' in item ? item as Value : null
}
function statusLabel(status: string) { return ({ NEEDS_REVIEW: 'Needs review', REVIEWED: 'Reviewed', PROCESSING: 'Processing', QUEUED: 'Queued', FAILED: 'Failed', EXTRACTED: 'Extracted' } as Record<string, string>)[status] || status }

function App() {
  return <BrowserRouter><AppRoutes /></BrowserRouter>
}

function AppRoutes() {
  const navigate = useNavigate()
  const location = useLocation()
  const [token, setToken] = useState(() => sessionStorage.getItem('lekhatrace_token') || '')
  const [user, setUser] = useState<User | null>(null)
  const [companies, setCompanies] = useState<Company[]>([])
  const [companyId, setCompanyId] = useState(() => sessionStorage.getItem('lekhatrace_company_id') || '')
  const [inbox, setInbox] = useState<Inbox>({ items: [], total: 0, metrics: {} })
  const [config, setConfig] = useState<UploadConfig | null>(null)
  const [loginError, setLoginError] = useState('')
  const [pageError, setPageError] = useState('')
  const [uploadError, setUploadError] = useState('')
  const [loading, setLoading] = useState(false)
  const [authBusy, setAuthBusy] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [progress, setProgress] = useState(0)
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState('ALL')
  const [mobileNavOpen, setMobileNavOpen] = useState(false)
  const [vendors, setVendors] = useState<{ id: string; legal_name: string; gstin: string | null; status: string }[]>([])
  const [vendorsLoading, setVendorsLoading] = useState(false)
  const path = location.pathname
  const reviewMatch = path.match(/^\/app\/review\/([^/]+)\/?$/)
  const selectedId = reviewMatch ? decodeURIComponent(reviewMatch[1]) : ''
  const view: 'dashboard' | 'inbox' | 'review' | 'accounting' | 'vendors' | 'banking' | 'financial-intelligence' | 'reports' | 'gst-reconciliation' | 'workflows' | 'copilot' | 'inventory' = reviewMatch ? 'review' : path === '/app/accounting' ? 'accounting' : path === '/app/invoices' ? 'inbox' : path === '/app/vendors' ? 'vendors' : path === '/app/banking' ? 'banking' : path === '/app/financial-intelligence' ? 'financial-intelligence' : path === '/app/reports' ? 'reports' : path === '/app/gst-reconciliation' ? 'gst-reconciliation' : path === '/app/workflows' ? 'workflows' : path === '/app/copilot' ? 'copilot' : path === '/app/inventory' ? 'inventory' : 'dashboard'
  const [processing, setProcessing] = useState<Processing | null>(null)
  const [activeField, setActiveField] = useState('invoice_number')
  const [edits, setEdits] = useState<Record<string, string>>({})
  const [lineItems, setLineItems] = useState<Record<string, string>[]>([])
  const [lineItemsChanged, setLineItemsChanged] = useState(false)
  const [page, setPage] = useState(1)
  const [previewUrl, setPreviewUrl] = useState('')
  const [saveMessage, setSaveMessage] = useState('')
  const fileInput = useRef<HTMLInputElement>(null)
  const company = companies.find((item) => item.id === companyId) || null
  const selected = inbox.items.find((item) => item.document_id === selectedId) || null
  const filtered = useMemo(() => inbox.items.filter((item) => {
    const q = search.trim().toLowerCase()
    const match = !q || [item.filename, item.invoice_number, item.supplier_name].some((v) => (v || '').toLowerCase().includes(q))
    return match && (filter === 'ALL' || item.status === filter)
  }), [inbox.items, search, filter])
  const clearSession = useCallback(() => {
    sessionStorage.removeItem('lekhatrace_token')
    sessionStorage.removeItem('lekhatrace_company_id')
    setToken(''); setUser(null); setCompanies([]); setCompanyId(''); setInbox({ items: [], total: 0, metrics: {} }); setProcessing(null)
  }, [])
  const api = useCallback(async (path: string, init: RequestInit = {}) => {
    const response = await fetch(`${API_BASE}${path}`, { ...init, headers: { ...(init.headers || {}), ...(token ? { Authorization: `Bearer ${token}` } : {}), ...(companyId ? { 'X-Company-ID': companyId } : {}) } })
    if (response.status === 401) clearSession()
    return response
  }, [token, companyId, clearSession])
  const loadInbox = useCallback(async () => {
    if (!token || !companyId) return
    setLoading(true); setPageError('')
    try {
      const response = await api('/invoices')
      const body = await response.json()
      if (!response.ok) throw new Error(message(body, 'Could not load invoices.'))
      setInbox(body as Inbox)
    } catch (error) { setPageError(error instanceof Error ? error.message : 'Could not load invoices.') }
    finally { setLoading(false) }
  }, [token, companyId, api])
  const loadProcessing = useCallback(async (documentId: string) => {
    try {
      const response = await api(`/documents/${documentId}/processing`)
      const body = await response.json()
      if (!response.ok) throw new Error(message(body, 'Processing details are unavailable.'))
      setProcessing(body as Processing)
      setLineItems(((body as Processing).extraction.line_items as Value[] || []).map((row) => {
        const source = row as unknown as Record<string, Value>
        return Object.fromEntries(Object.entries(source).map(([key, item]) => [key, item?.value == null ? '' : String(item.value)]))
      }))
      setLineItemsChanged(false); setEdits({}); setPage(1)
    } catch (error) { setPageError(error instanceof Error ? error.message : 'Processing details are unavailable.') }
  }, [api])
  const loadPreview = useCallback(async (documentId: string, pageNumber: number) => {
    try {
      const response = await api(`/documents/${documentId}/pages/${pageNumber}/preview`)
      if (!response.ok) throw new Error('Authenticated page preview is unavailable.')
      const blob = await response.blob()
      setPreviewUrl((old) => { if (old) URL.revokeObjectURL(old); return URL.createObjectURL(blob) })
    } catch (error) { setPageError(error instanceof Error ? error.message : 'Page preview is unavailable.') }
  }, [api])
  useEffect(() => { if (previewUrl) return () => URL.revokeObjectURL(previewUrl) }, [previewUrl])
  useEffect(() => {
    if (!token) return
    let cancelled = false
    fetch(`${API_BASE}/auth/me`, { headers: { Authorization: `Bearer ${token}` } }).then(async (response) => {
      const body = await response.json()
      if (!response.ok) throw new Error(message(body, 'Your session has expired.'))
      if (!cancelled) {
        const authorized: Company[] = body.companies || []
        const current = authorized.find((entry) => entry.id === companyId) || authorized.find((entry) => entry.id === sessionStorage.getItem('lekhatrace_company_id'))
        const nextCompany = current?.id || (authorized.length === 1 ? authorized[0].id : '')
        setUser(body.user); setCompanies(authorized); setCompanyId(nextCompany)
        if (nextCompany) sessionStorage.setItem('lekhatrace_company_id', nextCompany)
        else sessionStorage.removeItem('lekhatrace_company_id')
      }
    }).catch(() => { if (!cancelled) clearSession() })
    return () => { cancelled = true }
  }, [token, clearSession, companyId])
  useEffect(() => {
    if (!token || !companyId) return
    void loadInbox()
    const timer = window.setInterval(() => { void loadInbox() }, 5000)
    return () => window.clearInterval(timer)
  }, [token, companyId, loadInbox])
  useEffect(() => {
    if (view !== 'vendors' || !token || !companyId) return
    let cancelled = false
    setVendorsLoading(true)
    api('/vendors').then(async (response) => {
      const body = await response.json()
      if (!response.ok) throw new Error(message(body, 'Could not load vendors.'))
      if (!cancelled) setVendors(Array.isArray(body) ? body : body.items || [])
    }).catch((error) => { if (!cancelled) setPageError(error instanceof Error ? error.message : 'Could not load vendors.') })
      .finally(() => { if (!cancelled) setVendorsLoading(false) })
    return () => { cancelled = true }
  }, [view, token, companyId, api])
  useEffect(() => {
    if (!token || !companyId) return
    let cancelled = false
    fetch(`${API_BASE}/documents/config`, { cache: 'no-store' }).then(async (response) => {
      if (!response.ok) throw new Error('Upload configuration is unavailable.')
      const value = await response.json()
      if (!cancelled) setConfig(value as UploadConfig)
    }).catch(() => { if (!cancelled) setPageError('Backend processing configuration is unavailable.') })
    return () => { cancelled = true }
  }, [token, companyId])
  useEffect(() => {
    if (view === 'review' && selectedId) {
      void loadProcessing(selectedId)
    }
  }, [view, selectedId, loadProcessing])
  useEffect(() => {
    if (view === 'review' && selectedId) void loadPreview(selectedId, page)
  }, [view, selectedId, page, loadPreview])

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setLoginError(''); setAuthBusy(true)
    const form = new FormData(event.currentTarget)
    try {
      const response = await fetch(`${API_BASE}/auth/login`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email: form.get('email'), password: form.get('password') }) })
      const body = await response.json()
      if (!response.ok) throw new Error(message(body, 'Sign in failed.'))
      const authorized: Company[] = body.companies || []
      const nextCompany = authorized.length === 1 ? authorized[0].id : ''
      sessionStorage.setItem('lekhatrace_token', body.access_token)
      if (nextCompany) sessionStorage.setItem('lekhatrace_company_id', nextCompany)
      else sessionStorage.removeItem('lekhatrace_company_id')
      setToken(body.access_token); setUser(body.user); setCompanies(authorized); setCompanyId(nextCompany)
      navigate(nextCompany ? '/app' : '/select-company', { replace: true })
    } catch (error) { setLoginError(error instanceof Error ? error.message : 'Sign in failed. Check your connection and try again.') }
    finally { setAuthBusy(false) }
  }
  async function uploadFile(file: File) {
    setUploadError('')
    let currentConfig: UploadConfig
    try {
      const response = await fetch(`${API_BASE}/documents/config`, { cache: 'no-store' })
      if (!response.ok) throw new Error('Upload configuration is unavailable.')
      currentConfig = await response.json() as UploadConfig; setConfig(currentConfig)
    } catch { setUploadError('Upload configuration could not be refreshed. Try again.'); return }
    if (!currentConfig.supported_formats.some((ext) => file.name.toLowerCase().endsWith(ext)) || !file.size || file.size > currentConfig.max_file_size_bytes) {
      setUploadError(!file.size ? 'This file is empty.' : file.size > currentConfig.max_file_size_bytes ? `File exceeds ${bytesLabel(currentConfig.max_file_size_bytes)}.` : 'Choose a PDF, PNG, or JPEG invoice.')
      return
    }
    if (!companyId) return
    setUploading(true); setProgress(0)
    const form = new FormData(); form.append('file', file)
    const request = new XMLHttpRequest(); request.open('POST', `${API_BASE}/documents`); request.setRequestHeader('Authorization', `Bearer ${token}`); request.setRequestHeader('X-Company-ID', companyId)
    request.upload.onprogress = (event) => { if (event.lengthComputable) setProgress(Math.round(event.loaded / event.total * 100)) }
    request.onload = async () => {
      let body: Record<string, unknown> = {}
      try { body = JSON.parse(request.responseText) as Record<string, unknown> } catch { /* generic response */ }
      if (request.status < 200 || request.status >= 300) {
        if (request.status === 401) clearSession()
        setUploadError(message(body, request.status === 409 ? 'This invoice was already uploaded.' : 'Upload failed.')); setUploading(false); return
      }
      const documentId = String(body.id)
      try {
        const processingResponse = await api(`/documents/${documentId}/process`, { method: 'POST' })
        const result = await processingResponse.json()
        if (!processingResponse.ok && processingResponse.status !== 409) throw new Error(message(result, 'Invoice uploaded, but processing could not start.'))
      } catch (error) { setUploadError(error instanceof Error ? error.message : 'Invoice uploaded, but processing could not start.') }
      setUploading(false); setProgress(0); navigate('/app/invoices'); await loadInbox()
    }
    request.onerror = () => { setUploadError('Network error while uploading.'); setUploading(false) }
    request.send(form)
  }
  function chooseFile(event: ChangeEvent<HTMLInputElement>) { const file = event.currentTarget.files?.[0]; if (file) void uploadFile(file); event.currentTarget.value = '' }
  function dropFile(event: DragEvent<HTMLDivElement>) { event.preventDefault(); if (event.dataTransfer.files[0]) void uploadFile(event.dataTransfer.files[0]) }
  async function saveReview(markReviewed: boolean) {
    if (!selected) return
    setSaveMessage('')
    try {
      const payload: Record<string, unknown> = { fields: Object.fromEntries(Object.entries(edits).map(([key, value]) => [key, value === '' ? null : value])), mark_reviewed: markReviewed }
      if (lineItemsChanged) payload.line_items = lineItems.map((line) => Object.fromEntries(Object.entries(line).map(([key, value]) => [key, ['quantity', 'unit_price', 'discount', 'taxable_value', 'gst_rate', 'cgst', 'sgst', 'igst', 'tax_rate', 'tax_amount', 'line_total'].includes(key) && value === '' ? null : ['quantity', 'unit_price', 'discount', 'taxable_value', 'gst_rate', 'cgst', 'sgst', 'igst', 'tax_rate', 'tax_amount', 'line_total'].includes(key) ? value : value])))
      const response = await api(`/documents/${selected.document_id}/extraction/review`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
      const body = await response.json()
      if (!response.ok) throw new Error(message(body, 'Review could not be saved.'))
      setProcessing(body as Processing); setEdits({}); setSaveMessage(markReviewed ? 'Review completed and saved to the invoice record.' : 'Corrections saved to the review history.')
      await loadInbox()
    } catch (error) { setSaveMessage(error instanceof Error ? error.message : 'Review could not be saved.') }
  }
  async function retryProcessing(documentId: string) {
    try { const response = await api(`/documents/${documentId}/retry`, { method: 'POST' }); const body = await response.json(); if (!response.ok) throw new Error(message(body, 'Retry could not be started.')); await loadInbox() }
    catch (error) { setPageError(error instanceof Error ? error.message : 'Retry failed.') }
  }

  const openReview = (documentId: string) => { navigate(`/app/review/${encodeURIComponent(documentId)}`); setProcessing(null); setPageError(''); setSaveMessage('') }
  const beginReview = async (item: InboxItem) => {
    if (item.status === 'UPLOADED') {
      try {
        const response = await api(`/documents/${item.document_id}/process`, { method: 'POST' })
        const body = await response.json()
        if (!response.ok) throw new Error(message(body, 'Processing could not be started.'))
      } catch (error) { setPageError(error instanceof Error ? error.message : 'Processing could not be started.'); return }
    }
    openReview(item.document_id)
  }
  const activeEvidence = getField(processing, activeField)?.evidence?.[0]
  const extractedLineItems = (processing?.extraction.line_items as unknown as Record<string, Value>[] | undefined) || []
  const maxPages = selected ? selected.mime_type === 'application/pdf' ? selected.page_count : 1 : 1
  const displayName = selected ? processing?.extraction.invoice_number && typeof processing.extraction.invoice_number === 'object' ? String((processing.extraction.invoice_number as Value).value || selected.filename) : selected.filename : ''

  const isProtectedPath = path === '/select-company' || path === '/app' || path.startsWith('/app/')
  const validAppPath = path === '/app' || ['/app/invoices', '/app/accounting', '/app/vendors', '/app/banking', '/app/financial-intelligence', '/app/reports', '/app/gst-reconciliation', '/app/workflows', '/app/copilot', '/app/inventory'].includes(path) || Boolean(reviewMatch)
  const go = (target: 'dashboard' | 'inbox' | 'accounting' | 'vendors' | 'banking' | 'financial-intelligence' | 'reports' | 'gst-reconciliation' | 'workflows' | 'copilot' | 'inventory') => {
    setMobileNavOpen(false)
    navigate(({ dashboard: '/app', inbox: '/app/invoices', accounting: '/app/accounting', vendors: '/app/vendors', banking: '/app/banking', 'financial-intelligence': '/app/financial-intelligence', reports: '/app/reports', 'gst-reconciliation': '/app/gst-reconciliation', workflows: '/app/workflows', copilot: '/app/copilot', inventory: '/app/inventory' })[target])
  }
  const selectCompany = (id: string) => {
    sessionStorage.setItem('lekhatrace_company_id', id)
    setCompanyId(id)
    navigate('/app', { replace: true })
  }
  if (!token && isProtectedPath) return <Navigate to="/login" replace state={{ from: path }} />
  if (path === '/signup') return token ? (user ? <Navigate to={companyId ? '/app' : '/select-company'} replace /> : <main className="loading-screen"><LoaderCircle className="spin" /> Checking your session…</main>) : <SignupPage />
  if (path === '/') return token ? (user ? <Navigate to={companyId ? '/app' : '/select-company'} replace /> : <main className="loading-screen"><LoaderCircle className="spin" /> Checking your session…</main>) : <LandingPage />
  if (path === '/login') return token ? (user ? <Navigate to={companyId ? '/app' : '/select-company'} replace /> : <main className="loading-screen"><LoaderCircle className="spin" /> Checking your session…</main>) : <LoginPage onSubmit={signIn} error={loginError} busy={authBusy} />
  if (token && !user) return <main className="loading-screen"><LoaderCircle className="spin" /> Loading workspace…</main>
  if (path === '/select-company') return token && user ? <CompanySelectionPage companies={companies} onSelect={selectCompany} onSignOut={clearSession} /> : <Navigate to="/login" replace />
  if (isProtectedPath && (!token || !user)) return <Navigate to="/login" replace state={{ from: path }} />
  if (isProtectedPath && !companyId) return <Navigate to="/select-company" replace />
  if (isProtectedPath && !validAppPath) return <Navigate to="/app" replace />
  if (!isProtectedPath) return <Navigate to={token ? (companyId ? '/app' : '/select-company') : '/'} replace />

  return <div className="app-shell intelligence-shell">
    {mobileNavOpen && <button className="mobile-nav-backdrop" aria-label="Close navigation" onClick={() => setMobileNavOpen(false)} />}
    <aside className={`sidebar ${mobileNavOpen ? 'sidebar-open' : ''}`}>
      <div className="sidebar-brand-row"><Link className="brand" to="/app" onClick={() => go('dashboard')}><span className="brand-mark small">L</span><span>LekhaTrace<span className="brand-ai"> AI</span></span></Link><span className="sidebar-workspace-tag">ACCOUNTING WORKSPACE</span></div>
      <div className="company-select-wrap"><span className="nav-label">COMPANY</span><label className="company-select"><span className="company-avatar">{company?.name?.slice(0, 1) || 'C'}</span><select aria-label="Select company" value={companyId} onChange={(event) => selectCompany(event.target.value)}>{companies.map((entry) => <option key={entry.id} value={entry.id}>{entry.name}</option>)}</select><ChevronDown size={15} /></label>{company?.gstin && <span className="gstin-label">GSTIN · {company.gstin}</span>}</div>
      <nav className="side-nav" aria-label="Main navigation"><span className="nav-label">WORKSPACE</span><button className={`nav-link ${view === 'dashboard' ? 'active' : ''}`} onClick={() => go('dashboard')}><Activity size={17} />Overview</button><button className={`nav-link ${view === 'inbox' ? 'active' : ''}`} onClick={() => go('inbox')}><FileText size={17} />Invoices<span className="nav-count">{inbox.total}</span></button><button className={`nav-link ${view === 'inbox' && filter === 'NEEDS_REVIEW' ? 'active' : ''}`} onClick={() => { setFilter('NEEDS_REVIEW'); go('inbox') }}><Clock3 size={17} />Review queue<span className="nav-count">{inbox.metrics.NEEDS_REVIEW || 0}</span></button><button className={`nav-link ${view === 'workflows' ? 'active' : ''}`} onClick={() => go('workflows')}><RefreshCw size={17} />Agent Review Center</button><button className={`nav-link ${view === 'accounting' ? 'active' : ''}`} onClick={() => go('accounting')}><BookOpenCheck size={17} />Accounting</button><button className={`nav-link ${view === 'copilot' ? 'active' : ''}`} onClick={() => go('copilot')}><BrainCircuit size={17} />Accounting copilot</button><button className={`nav-link ${view === 'reports' ? 'active' : ''}`} onClick={() => go('reports')}><Activity size={17} />Financial reports</button><button className={`nav-link ${view === 'gst-reconciliation' ? 'active' : ''}`} onClick={() => go('gst-reconciliation')}><ShieldCheck size={17} />GST reconciliation</button><button className={`nav-link ${view === 'banking' ? 'active' : ''}`} onClick={() => go('banking')}><ArrowRightLeft size={17} />Bank reconciliation</button><button className={`nav-link ${view === 'financial-intelligence' ? 'active' : ''}`} onClick={() => go('financial-intelligence')}><BrainCircuit size={17} />Financial intelligence</button><button className={`nav-link ${view === 'vendors' ? 'active' : ''}`} onClick={() => go('vendors')}><Landmark size={17} />Vendors</button><button className={`nav-link ${view === 'inventory' ? 'active' : ''}`} onClick={() => go('inventory')}><Activity size={17} />Inventory</button></nav>
      <div className="sidebar-bottom"><div className="help-card"><ShieldCheck size={17} /><span><strong>Evidence stays visible</strong><small>Values link to their invoice source.</small></span></div><button className="profile-button" onClick={clearSession}><span className="user-avatar">{user?.full_name.slice(0, 1)}</span><span className="profile-name"><strong>{user?.full_name}</strong><small>{user?.email}</small></span><LogOut size={16} /><span className="profile-signout-label">Sign out</span></button></div>
    </aside>
    <main className="main-area"><header className="topbar"><button className="mobile-nav-toggle" aria-label="Open navigation" onClick={() => setMobileNavOpen(true)}><Menu size={20} /></button><div className="breadcrumb">Workspace <span>/</span> <strong>{view === 'review' ? 'Invoice review' : view === 'accounting' ? 'Accounting review' : view === 'banking' ? 'Bank reconciliation' : view === 'financial-intelligence' ? 'Financial intelligence' : view === 'reports' ? 'Financial reports' : view === 'gst-reconciliation' ? 'GST reconciliation' : view === 'workflows' ? 'Agent Review Center' : view === 'vendors' ? 'Vendors' : view === 'dashboard' ? 'Overview' : 'Invoices'}</strong></div><div className="topbar-right"><span className="topbar-company">{company?.name}</span><span className="privacy-pill"><ShieldCheck size={15} /> Private workspace</span><span className="topbar-avatar">{user?.full_name.slice(0, 1)}</span></div></header>
      {pageError && <div className="alert alert-error global-error"><AlertCircle size={17} /><span>{pageError}</span><button onClick={() => setPageError('')} aria-label="Dismiss"><X size={16} /></button></div>}
      {view === 'inventory' ? <InventoryWorkspace api={api} /> : view === 'copilot' ? <AccountingCopilot key={companyId} api={api} /> : view === 'workflows' ? <WorkflowCenter api={api} onReview={openReview} /> : view === 'accounting' ? <AccountingReview items={inbox.items} api={api} onBack={() => go('dashboard')} onReview={(documentId) => { openReview(documentId) }} /> : view === 'reports' ? <FinancialReports api={api} /> : view === 'gst-reconciliation' ? <GstReconciliation api={api} /> : view === 'banking' ? <BankReconciliation api={api} /> : view === 'financial-intelligence' ? <FinancialIntelligence api={api} /> : view === 'vendors' ? <section className="page-content">
        <header className="page-heading"><div><p className="eyebrow">COMPANY DIRECTORY</p><h1>Vendors</h1><p className="page-subtitle">Supplier records available to {company?.name || 'this company'}.</p></div></header>
        <section className="documents-panel vendor-panel"><div className="vendor-table-head"><span>VENDOR</span><span>GSTIN</span><span>STATUS</span></div>{vendorsLoading ? <div className="state-panel"><LoaderCircle className="spin" /><strong>Loading vendors</strong></div> : vendors.length ? vendors.map((vendor) => <div className="vendor-row" key={vendor.id}><span className="vendor-name"><span className="company-avatar"><Landmark size={15} /></span><strong>{vendor.legal_name}</strong></span><span>{vendor.gstin || 'GSTIN not recorded'}</span><span className="status-pill status-reviewed">{vendor.status || 'ACTIVE'}</span></div>) : <div className="state-panel empty-state"><div className="empty-art"><Landmark size={24} /></div><strong>No vendors in this workspace</strong><span>Vendor records appear here when they have been added for this company.</span></div>}</section>
      </section> : view !== 'review' ? <section className="page-content">
        <div className="page-heading"><div><p className="eyebrow">INVOICE INTELLIGENCE</p><h1>{view === 'dashboard' ? 'Good work starts with clear evidence.' : 'Invoice inbox'}</h1><p className="page-subtitle">{company?.name || 'Your company'} · Evidence-linked extraction with human review.</p></div><div className="heading-meta"><span className="secure-caption"><ShieldCheck size={15} /> Tenant protected</span></div></div>
        <div className="metric-grid"><article className="metric-card"><span>Total invoices</span><strong>{inbox.total}</strong><small>Documents in this workspace</small></article><article className="metric-card"><span>Processing</span><strong>{(inbox.metrics.PROCESSING || 0) + (inbox.metrics.QUEUED || 0)}</strong><small>Queued or being analyzed</small></article><article className="metric-card metric-warn"><span>Needs review</span><strong>{inbox.metrics.NEEDS_REVIEW || 0}</strong><small>Waiting for a human check</small></article><article className="metric-card metric-good"><span>Reviewed</span><strong>{inbox.metrics.REVIEWED || 0}</strong><small>Corrections saved with history</small></article><article className="metric-card metric-error"><span>Failed</span><strong>{inbox.metrics.FAILED || 0}</strong><small>Can be retried explicitly</small></article></div>
        <div className="upload-card intelligence-upload" onDragOver={(event) => event.preventDefault()} onDrop={dropFile}><div className="upload-icon"><CloudUpload size={23} /></div><div className="upload-copy"><h2>Upload a purchase invoice</h2><p>Drop a PDF or image here, or choose a file. Processing starts after upload.</p><span>{config ? `${config.supported_formats.map((ext) => ext.replace('.', '').toUpperCase()).join(', ')} · Up to ${bytesLabel(config.max_file_size_bytes)} · ${config.ai_mode === 'gemini' ? 'Gemini-assisted extraction enabled' : 'Deterministic extraction'} · OCR: ${config.ocr_engine}` : 'Loading backend upload settings…'}</span></div><button className="button button-primary" onClick={() => fileInput.current?.click()} disabled={!config || uploading}><Upload size={17} />{uploading ? 'Uploading…' : 'Choose invoice'}</button><input ref={fileInput} type="file" className="visually-hidden" accept={config?.supported_formats.join(',') || ''} onChange={chooseFile} />{uploading && <div className="progress-row"><span>Uploading document</span><strong>{progress}%</strong><div className="progress-track"><div style={{ width: `${progress}%` }} /></div></div>}</div>
        {uploadError && <div className="alert alert-error"><AlertCircle size={17} /><span>{uploadError}</span><button onClick={() => setUploadError('')} aria-label="Dismiss"><X size={16} /></button></div>}
        <div className="section-heading"><div><h2>{view === 'dashboard' ? 'Recent invoices' : 'All invoices'}</h2><p>Open an invoice to inspect extracted fields and source evidence.</p></div><div className="table-actions"><label className="search-box"><Search size={16} /><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search invoice or supplier" /></label><select className="filter-select" aria-label="Filter invoices" value={filter} onChange={(event) => setFilter(event.target.value)}><option value="ALL">All statuses</option><option value="UPLOADED">Uploaded</option><option value="NEEDS_REVIEW">Needs review</option><option value="REVIEWED">Reviewed</option><option value="PROCESSING">Processing</option><option value="FAILED">Failed</option></select><button className="icon-button" onClick={() => void loadInbox()} aria-label="Refresh invoices"><RefreshCw size={17} /></button></div></div>
        <section className="documents-panel invoice-table"><div className="invoice-table-head"><span>INVOICE / DOCUMENT</span><span>SUPPLIER</span><span>INVOICE DATE</span><span>TOTAL</span><span>STATUS</span><span /></div>{loading && !inbox.items.length ? <div className="state-panel"><LoaderCircle className="spin" /><strong>Loading invoices</strong></div> : filtered.length ? filtered.slice(0, view === 'dashboard' ? 8 : 200).map((item) => <div className="invoice-row" key={item.document_id}><button className="invoice-title" onClick={() => void beginReview(item)}><span className="file-icon">{item.filename.toLowerCase().endsWith('.pdf') ? <FileText size={18} /> : <FileImage size={18} />}</span><span><strong>{item.invoice_number || item.filename}</strong><small>{item.filename}</small></span></button><span className="invoice-cell">{item.supplier_name || 'Not identified'}</span><span className="invoice-cell">{dateLabel(item.invoice_date)}</span><span className="invoice-cell amount-cell">{money(item.grand_total, item.currency)}</span><span><span className={`status-pill status-${item.status.toLowerCase()}`}>{item.status === 'REVIEWED' && <Check size={13} />}{item.status === 'PROCESSING' && <LoaderCircle size={13} className="spin" />}{statusLabel(item.status)}</span></span><span className="row-actions">{item.status === 'FAILED' ? <button className="button button-secondary compact-button" onClick={() => void retryProcessing(item.document_id)}>Retry</button> : <button className="row-open" onClick={() => void beginReview(item)} aria-label={item.status === 'UPLOADED' ? 'Process invoice' : 'Open invoice'}>{item.status === 'UPLOADED' ? <Sparkles size={16} /> : <ArrowRight size={17} />}</button>}</span></div>) : <div className="state-panel empty-state"><div className="empty-art"><FileText size={26} /></div><strong>{search || filter !== 'ALL' ? 'No invoices match this view' : 'Your invoice inbox is ready'}</strong><span>{search || filter !== 'ALL' ? 'Clear the search or choose another status.' : 'Upload a synthetic invoice to see extraction, evidence and review together.'}</span>{!inbox.total && <button className="button button-secondary" onClick={() => fileInput.current?.click()}><Plus size={16} /> Upload first invoice</button>}</div>}</section>
        <p className="workflow-note"><ShieldCheck size={15} /> Every source file stays private. AI suggestions never approve or post accounting entries.</p>
      </section> : <section className="review-page">
        <div className="review-toolbar"><button className="back-button" onClick={() => go('inbox')}><ArrowLeft size={17} /> Back to invoices</button><div className="review-title"><span className={`status-pill status-${processing?.status.toLowerCase() || 'processing'}`}>{statusLabel(processing?.status || 'PROCESSING')}</span><h1>{displayName}</h1><span>{selected?.filename} · {processing?.engine_name || 'Preparing local extraction…'}</span></div><div className="review-actions"><button className="button button-secondary" onClick={() => void loadProcessing(selectedId)}><RefreshCw size={15} />Refresh</button><button className="button button-primary" onClick={() => void saveReview(false)} disabled={!processing || !['NEEDS_REVIEW', 'REVIEWED', 'EXTRACTED'].includes(processing.status)}>Save corrections</button><button className="button button-review" onClick={() => void saveReview(true)} disabled={!processing || !['NEEDS_REVIEW', 'REVIEWED', 'EXTRACTED'].includes(processing.status)}><Check size={16} />Mark reviewed</button></div></div>
        {saveMessage && <div className={`alert ${saveMessage.includes('could not') || saveMessage.includes('required') || saveMessage.includes('validation') ? 'alert-error' : 'alert-success'}`}><Check size={16} /><span>{saveMessage}</span><button onClick={() => setSaveMessage('')}><X size={15} /></button></div>}
        {processing?.error_message && <div className="alert alert-error"><AlertCircle size={17} /><span>{processing.error_message}</span>{processing.status === 'FAILED' && <button className="button button-secondary" onClick={() => void retryProcessing(selectedId)}>Retry processing</button>}</div>}
        {processing && <div className="review-layout"><section className="source-panel"><div className="panel-heading"><div><span className="eyebrow">SOURCE DOCUMENT</span><h2>Evidence page</h2></div><div className="page-controls"><button className="icon-button" aria-label="Previous page" onClick={() => setPage((n) => Math.max(1, n - 1))} disabled={page <= 1}><ArrowLeft size={16} /></button><span>Page {page} of {maxPages}</span><button className="icon-button" aria-label="Next page" onClick={() => setPage((n) => Math.min(maxPages, n + 1))} disabled={page >= maxPages}><ArrowRight size={16} /></button></div></div><div className="source-viewer"><div className="source-image-wrap">{previewUrl ? <><img src={previewUrl} alt={`Invoice page ${page}`} />{activeEvidence?.page_number === page && activeEvidence.bounding_box && <div className="evidence-highlight" style={{ left: `${activeEvidence.bounding_box[0] * 100}%`, top: `${activeEvidence.bounding_box[1] * 100}%`, width: `${(activeEvidence.bounding_box[2] - activeEvidence.bounding_box[0]) * 100}%`, height: `${(activeEvidence.bounding_box[3] - activeEvidence.bounding_box[1]) * 100}%` }} />}</> : <div className="preview-state"><LoaderCircle className="spin" /> Loading authenticated page…</div>}</div></div><div className="source-note"><ShieldCheck size={15} /> Preview loaded through a company-authenticated endpoint.</div><div className="evidence-card"><span className="eyebrow">SELECTED FIELD EVIDENCE</span><strong>{sections.flatMap((section) => section.fields).find((field) => field.key === activeField)?.label || activeField}</strong>{activeEvidence?.source_text ? <blockquote>{activeEvidence.source_text}</blockquote> : <p>No source text was confidently linked. Verify this value against the invoice.</p>}<div className="evidence-meta"><span>{activeEvidence?.status?.replaceAll('_', ' ') || 'NOT FOUND'}</span><span>Evidence score {activeEvidence ? `${Math.round(Number(activeEvidence.confidence) * 100)}%` : '—'}</span>{activeEvidence?.page_number && <button onClick={() => setPage(activeEvidence.page_number!)}>Page {activeEvidence.page_number}</button>}</div></div></section>
          <section className="extraction-panel"><div className="extraction-heading"><div><span className="eyebrow">EXTRACTION REVIEW</span><h2>Check each value against its evidence</h2></div><span className="method-tag"><Sparkles size={14} />{String(processing.extraction.extraction_method || 'local extraction')}</span></div>{processing.validation.length > 0 && <div className="validation-box"><strong><AlertCircle size={16} /> Review checks</strong>{processing.validation.map((item, index) => <p key={`${item.code}-${index}`}><b>{item.field.replaceAll('_', ' ')}</b> · {item.message}</p>)}</div>}
            {sections.map((section) => <div className="field-section" key={section.title}><h3>{section.title}</h3><div className="field-grid">{section.fields.map((definition) => { const item = getField(processing, definition.key); const value = edits[definition.key] ?? (item?.value == null ? '' : String(item.value)); const focused = activeField === definition.key; return <label className={`extraction-field ${focused ? 'field-focused' : ''} ${item?.manually_corrected ? 'field-corrected' : ''}`} key={definition.key} onClick={() => { setActiveField(definition.key); if (item?.evidence?.[0]?.page_number) setPage(item.evidence[0].page_number) }}><span>{definition.label}{item?.manually_corrected ? <i>Human corrected</i> : <i>{item?.evidence?.[0]?.extraction_method?.startsWith('gemini-') ? 'AI proposed ? verify' : 'Deterministic ? verify'}</i>}</span>{definition.kind === 'boolean' ? <select value={value} onChange={(event) => setEdits((current) => ({ ...current, [definition.key]: event.target.value }))}><option value="">Not found</option><option value="true">Yes</option><option value="false">No</option></select> : <input type={definition.kind === 'date' ? 'date' : definition.kind === 'amount' ? 'number' : 'text'} step={definition.kind === 'amount' ? '0.01' : undefined} value={value} placeholder="Not found" onFocus={() => setActiveField(definition.key)} onChange={(event) => setEdits((current) => ({ ...current, [definition.key]: event.target.value }))} />}<small><span className={`field-validation validation-${item?.validation_status?.toLowerCase() || 'missing'}`}>{item?.validation_status?.replaceAll('_', ' ') || 'MISSING'}</span> · {item?.evidence?.[0]?.extraction_method || 'No extraction source'} ? {item?.confidence ? `${Math.round(Number(item.confidence) * 100)}% evidence score` : 'No evidence'}{item?.evidence?.[0]?.page_number ? ` · page ${item.evidence[0].page_number}` : ''}</small></label> })}</div></div>)}
            <div className="field-section line-items-section"><div className="line-items-heading"><div><h3>Line items</h3><p>Review descriptions and amounts found in invoice rows.</p></div><button className="button button-secondary compact-button" onClick={() => { setLineItems((rows) => [...rows, { description: '', hsn_sac_code: '', quantity: '', unit: '', unit_price: '', discount: '', taxable_value: '', gst_rate: '', cgst: '', sgst: '', igst: '', tax_category: '', tax_rate: '', tax_amount: '', line_total: '' }]); setLineItemsChanged(true) }}><Plus size={15} />Add line</button></div>{lineItems.length ? <div className="line-items-list">{lineItems.map((line, index) => <div className="line-item-card" key={index}><div className="line-item-top"><strong>Line {index + 1}</strong><button className="text-button" onClick={() => { setLineItems((rows) => rows.filter((_, i) => i !== index)); setLineItemsChanged(true) }}>Remove</button></div><label>Description<input value={line.description || ''} onChange={(event) => { setLineItems((rows) => rows.map((row, i) => i === index ? { ...row, description: event.target.value } : row)); setLineItemsChanged(true) }} /><small>{extractedLineItems[index]?.description?.evidence?.[0]?.extraction_method || 'Human entry'}{extractedLineItems[index]?.description?.evidence?.[0]?.page_number ? ` ? page ${extractedLineItems[index].description.evidence[0].page_number}` : ''}{extractedLineItems[index]?.description?.evidence?.[0]?.source_text ? ` ? ${extractedLineItems[index].description.evidence[0].source_text}` : ''}</small></label><div className="line-numbers">{(['quantity', 'unit_price', 'taxable_value', 'gst_rate', 'cgst', 'sgst', 'igst', 'tax_category', 'tax_rate', 'tax_amount', 'line_total'] as const).map((key) => { const evidence = extractedLineItems[index]?.[key]?.evidence?.[0]; return <label key={key}>{key.replaceAll('_', ' ')}<input type={key === 'tax_category' ? 'text' : 'number'} step="0.01" value={line[key] || ''} onChange={(event) => { setLineItems((rows) => rows.map((row, i) => i === index ? { ...row, [key]: event.target.value } : row)); setLineItemsChanged(true) }} /><small>{evidence?.extraction_method || 'Human entry'}{evidence?.page_number ? ` ? page ${evidence.page_number}` : ''}{evidence?.source_text ? ` ? ${evidence.source_text}` : ''}</small></label> })}</div></div>)}</div> : <div className="no-line-items">No invoice rows were confidently identified. Add them from the source if needed.</div>}</div>
            {processing.review_history.length > 0 && <div className="field-section history-section"><h3><History size={16} /> Review history</h3>{processing.review_history.map((entry) => <div className="history-row" key={entry.id}><span>{dateLabel(entry.created_at)}</span><strong>{Object.keys(entry.changes).join(', ') || 'Review marked complete'}</strong></div>)}</div>}
            <div className="review-footer"><span><ShieldCheck size={15} /> Saving corrections creates an audit record. Review does not post to accounting.</span><button className="button button-primary" onClick={() => void saveReview(true)} disabled={!['NEEDS_REVIEW', 'REVIEWED', 'EXTRACTED'].includes(processing.status)}>Save and mark reviewed</button></div>
          </section></div>}</section>}
    </main>
  </div>
}

export default App
