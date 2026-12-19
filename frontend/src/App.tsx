import { ModelPool } from './Performance'
import { Projects, type Profile } from './Projects'
import { QuotaNotice, type QuotaInfo } from './QuotaNotice'
import { ProviderStatus } from './ProviderStatus'
import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent, type DragEvent } from 'react'
import { sha256 } from '@noble/hashes/sha2.js'
import {
  Activity, AlertCircle, ArrowRight, BookOpenText, Check, Clock3, CloudOff, Download,
  Eye, FileImage, FileText, FolderOpen, History, Image as ImageIcon, LoaderCircle, LockKeyhole,
  RefreshCw, Search, Settings as SettingsIcon, ShieldCheck, Sparkles, Upload, Wifi, X,
} from 'lucide-react'
import { filterRecords, formatBytes, formatDuration, recordFields, recordValue, type RecordRow } from './utils'

type DocumentRow = { id: string; source_name: string; page: number | null; status: string; attempts: number; error?: string }
type Batch = {
  waiting?: { until: number | null; reason: string }
  updated_at?: string
  project?: { models: string; project_id: string; version: number; budget: number; used: number; duplicates: number; series: string }
  batch_id: string
  status: string
  total: number
  uploaded_bytes: number
  counts: Record<string, number>
  documents: DocumentRow[]
  elapsed_seconds: number
  eta_seconds: number | null
  throughput_per_minute: number
  paused_reason?: string | null
  quota?: QuotaInfo
}
type Usage = { requests_with_usage: number; prompt_tokens: number; completion_tokens: number; total_tokens: number }
type Settings = {
  enable_all_verified_models?: boolean; automatic?: boolean; max_approved_models?: number; verified_models?: string[]
  cooldowns?: Record<string, number>; api_key_configured: boolean; primary_provider: 'auto' | 'nvidia' | 'gemini' | 'groq'
  primary_model: string; fallback_model: string; max_concurrency: number; requests_per_minute: number
  processing_mode: string; enable_fallback_model: boolean; provider_paused: boolean; max_batch_files: number
  max_batch_mb: number; max_guideline_mb: number; max_template_mb: number; max_image_mb: number; max_pdf_mb: number
  concurrent_uploads: number; min_free_disk_gb: number; usage: Usage; quota_exhaustion_policy?: string
  session_id?: string
  configured_providers?: string[]
  providers?: Array<{ provider: string; enabled: boolean; credential_configured: boolean; verified: boolean; models?: Array<{ id: string; capability: string; use: string; check_status: string }> }>
}
type HistoryEntry = { id: string; status: string; total: number; created_at: string; complete: number; failed: number; unresolved: number; queued: number; processing: number; quota_events?: number }

const API = '/api'
const IMAGE_ACCEPT = '.jpg,.jpeg,.png,.webp,.tif,.tiff,.pdf'
const DEFAULT_QUOTA: QuotaInfo = { active: false, events: [], next_resume_at: null, policy: 'failover', remaining_eligible_providers: [], providers: [] }

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API}${path}`, init)
  const body = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`)
  return body as T
}

function prettyName(file: File) { return file.webkitRelativePath || file.name }
function recordSource(row: RecordRow) { return String(row._source_filename || '') }
function statusTone(status: string) {
  if (status === 'complete') return 'good'
  if (status === 'failed' || status === 'cancelled') return 'bad'
  if (status === 'unresolved' || status === 'partial' || status === 'paused_quota' || status === 'paused') return 'warn'
  return 'active'
}

export default function App() {
  const [page, setPage] = useState<'dashboard' | 'history'>('dashboard')
  const [settings, setSettings] = useState<Settings | null>(null)
  const [configuredProviders, setConfiguredProviders] = useState<string[]>([])
  const [settingsDraft, setSettingsDraft] = useState<Settings | null>(null)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [settingsBusy, setSettingsBusy] = useState(false)
  const [connectionMessage, setConnectionMessage] = useState('')
  const [connected, setConnected] = useState(false)
  const [project, setProject] = useState<Profile | null>(null)
  const [budget, setBudget] = useState(100)
  const [series, setSeries] = useState('')
  const [clientException, setClientException] = useState(false)
  const [doNotKeyException, setDoNotKeyException] = useState(false)
  const [typeHint, setTypeHint] = useState('')
  const [approvedModels, setApprovedModels] = useState<string[] | null>(null)
  const [automatic, setAutomatic] = useState<boolean | null>(null)
  const [fallback, setFallback] = useState<boolean | null>(null)
  const [mode, setMode] = useState('maximum')
  const [free, setFree] = useState(false)
  const [externalConsent, setExternalConsent] = useState(false)
  const [files, setFiles] = useState<File[]>([])
  const storedBatch = useRef(localStorage.getItem('historical-ai-batch') || '')
  const storedSession = useRef(localStorage.getItem('historical-ai-batch-session') || '')
  const sessionRef = useRef('')
  const [batchId, setBatchId] = useState('')
  const [serverSession, setServerSession] = useState('')
  const activeBatchId = useRef(batchId)
  activeBatchId.current = batchId
  const [batch, setBatch] = useState<Batch | null>(null)
  const resultState = useRef('')
  const [records, setRecords] = useState<RecordRow[]>([])
  const [history, setHistory] = useState<HistoryEntry[]>([])
  const [query, setQuery] = useState('')
  const [selectedRecord, setSelectedRecord] = useState<RecordRow | null>(null)
  const [imageDocument, setImageDocument] = useState<DocumentRow | null>(null)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [uploading, setUploading] = useState<{ index: number; total: number; name: string } | null>(null)
  const [dragging, setDragging] = useState(false)
  const [dismissedQuota, setDismissedQuota] = useState('')
  const fileInput = useRef<HTMLInputElement>(null)
  const folderInput = useRef<HTMLInputElement>(null)

  const verified = settings?.verified_models || []
  const maximum = settings?.max_approved_models ?? 32
  const models = approvedModels ?? verified.slice(0, settings?.enable_all_verified_models === false ? 1 : maximum)
  const autoRoute = automatic ?? settings?.automatic ?? true
  const autoRetry = fallback ?? settings?.enable_fallback_model ?? true
  const allCandidates = (settings?.providers || []).filter(p => p.enabled && p.credential_configured)
    .flatMap(p => (p.models || []).filter(m => m.capability === 'vision').map(m => p.provider + ':' + m.id))

  useEffect(() => { folderInput.current?.setAttribute('webkitdirectory', ''); folderInput.current?.setAttribute('directory', '') }, [])

  const refreshSettings = useCallback(async () => {
    try {
      const next = await request<Settings>('/settings')
      setSettings(next); setConnected(true)
      const nextSession = next.session_id || ''
      if (nextSession) {
        const previous = sessionRef.current
        if (previous && previous !== nextSession) {
          localStorage.removeItem('historical-ai-batch')
          localStorage.removeItem('historical-ai-batch-session')
          setBatchId(''); setBatch(null); setRecords([]); resultState.current = ''
        } else if (!previous) {
          if (storedBatch.current && storedSession.current === nextSession) setBatchId(storedBatch.current)
          else if (storedBatch.current) {
            localStorage.removeItem('historical-ai-batch')
            localStorage.removeItem('historical-ai-batch-session')
          }
        }
        sessionRef.current = nextSession
        setServerSession(nextSession)
      }
      try {
        const configured = await request<{ names?: string[] }>('/providers/configured')
        if (Array.isArray(configured.names)) setConfiguredProviders(configured.names)
      } catch { /* older backend or offline: fall back to settings.configured_providers */ }
    } catch { setConnected(false) }
  }, [])

  const refreshBatch = useCallback(async () => {
    if (!batchId) return
    try {
      const next = await request<Batch>(`/batches/${batchId}`)
      if (activeBatchId.current !== batchId) return
      setBatch(next)
      const stamp = JSON.stringify([batchId, next.updated_at, next.counts, next.project?.duplicates, next.project?.used, next.quota?.events?.length])
      if (resultState.current === stamp) return
      const data = await request<{ rows: RecordRow[]; verified: boolean }>(`/batches/${batchId}/results`)
      if (activeBatchId.current === batchId) { setRecords(data.rows); resultState.current = stamp }
    } catch { /* retain last known batch state during temporary disconnects */ }
  }, [batchId])

  useEffect(() => { void refreshSettings() }, [refreshSettings])
  useEffect(() => {
    if (!batchId) return
    localStorage.setItem('historical-ai-batch', batchId)
    if (serverSession) localStorage.setItem('historical-ai-batch-session', serverSession)
  }, [batchId, serverSession])
  useEffect(() => {
    if (!batchId) return
    void refreshBatch()
    const timer = window.setInterval(() => { void refreshBatch(); void refreshSettings() }, 2500)
    return () => window.clearInterval(timer)
  }, [batchId, refreshBatch, refreshSettings])

  async function runTask(task: () => Promise<void>) {
    setLoading(true); setError(''); setMessage('')
    try { await task() }
    catch (reason) { setError(reason instanceof Error ? reason.message : 'The request could not be completed.') }
    finally { setLoading(false) }
  }

  function mergeFiles(incoming: File[]) {
    setFiles(current => {
      const unique = new Map(current.map(file => [`${prettyName(file)}:${file.size}:${file.lastModified}`, file]))
      incoming.filter(file => IMAGE_ACCEPT.split(',').some(ext => file.name.toLowerCase().endsWith(ext)))
        .forEach(file => unique.set(`${prettyName(file)}:${file.size}:${file.lastModified}`, file))
      return [...unique.values()]
    })
  }
  function onFileChange(event: ChangeEvent<HTMLInputElement>) { mergeFiles(Array.from(event.target.files || [])); event.target.value = '' }
  function onDrop(event: DragEvent<HTMLDivElement>) { event.preventDefault(); setDragging(false); mergeFiles(Array.from(event.dataTransfer.files || [])) }

  const totalBytes = useMemo(() => files.reduce((sum, file) => sum + file.size, 0), [files])
  const dynamicFields = useMemo(() => recordFields(records), [records])
  const matchedRecords = useMemo(() => filterRecords(records, query), [records, query])
  const shownRecords = matchedRecords.slice(0, 100)
  const doneCount = batch ? batch.counts.complete + batch.counts.failed + batch.counts.unresolved + batch.counts.cancelled + (batch.counts.excluded || 0) : 0
  const progress = batch?.total ? Math.min(100, Math.round(doneCount / batch.total * 100)) : 0
  const overSize = !!settings && totalBytes > settings.max_batch_mb * 1024 * 1024
  const overCount = !!settings && files.length > settings.max_batch_files
  const tooLargeInputs = !!settings && files.some(file => file.size > (file.name.toLowerCase().endsWith('.pdf') ? settings.max_pdf_mb : settings.max_image_mb) * 1024 * 1024)
  const quota = batch?.quota || DEFAULT_QUOTA
  const quotaPaused = batch?.status === 'paused_quota'
  const completedCount = batch?.counts.complete || 0
  const remainingCount = batch ? batch.counts.queued + batch.counts.processing : 0
  const latestQuota = quota.events[0]
  const quotaKey = batch && latestQuota ? `${batch.batch_id}:${latestQuota.at}` : ''
  const quotaModalOpen = quota.active && quotaKey !== dismissedQuota

  const startReason = !project ? 'Choose an approved project first.'
    : !connected ? 'Connect the local API.'
    : !models.length ? 'Select a verified vision model.'
    : models.some(m => !verified.includes(m)) ? 'Review models that require verification.'
    : project.p14 && !series.trim() ? 'Enter the batch / series ID for this project.'
    : project.guide.conditional_fields.length && !series.trim() ? 'Enter the batch series to apply conditional rules.'
    : !files.length ? 'Select images or a folder.'
    : overSize || overCount || tooLargeInputs ? 'Reduce the selection to the displayed limits.'
    : !budget || budget < 1 || budget > 10000 ? 'Enter a request limit from 1 to 10000.'
    : !externalConsent || !free ? 'Confirm cloud permission and free usage.'
    : ''
  const canResumeUpload = !!batchId && !!project && batch?.batch_id === batchId
    && batch?.project?.project_id === project.project_id && batch.project.version === project.version
    && batch.project.series === series.trim() && JSON.stringify(JSON.parse(batch.project.models)) === JSON.stringify(models)

  async function checksum(file: File) {
    const hash = sha256.create()
    const chunkSize = 4 * 1024 * 1024
    for (let offset = 0; offset < file.size; offset += chunkSize) {
      hash.update(new Uint8Array(await file.slice(offset, Math.min(file.size, offset + chunkSize)).arrayBuffer()))
    }
    return Array.from(hash.digest()).map(value => value.toString(16).padStart(2, '0')).join('')
  }

  async function startBatch(resume = false) {
    if (startReason) throw new Error(startReason)
    if (!settings?.api_key_configured) throw new Error('Configure and enable a provider with a key in .env before processing.')
    if (!project) throw new Error('Choose an approved project first.')
    if (!files.length) throw new Error('Add images, TIFF files, or PDFs to the batch first.')
    let currentId = batchId
    if (!resume) {
      const created = await request<{ batch_id: string }>('/projects/' + project.project_id + '/start', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({
          version: project.version, models, mode, automatic: autoRoute, fallback: autoRetry, series, document_type: typeHint,
          series_id: project.p14 ? series.trim() : '', client_exception_confirmed: project.p14 ? clientException : false,
          do_not_key_exception: project.p14 ? doNotKeyException : false,
          budget, external_authorized: externalConsent, free_usage_confirmed: free,
        }),
      })
      currentId = created.batch_id; setBatchId(currentId)
    } else if (currentId) {
      await request(`/batches/${currentId}/resume`, { method: 'POST' })
    }
    const uploaded = await request<{ checksums: string[] }>(`/batches/${currentId}/uploaded-checksums`)
    const known = new Set(uploaded.checksums)
    let skipped = 0, queued = 0, cursor = 0, finished = 0
    const uploadWorker = async () => {
      for (;;) {
        const index = cursor++; if (index >= files.length) return
        const file = files[index]
        const hash = await checksum(file)
        if (known.has(hash) && resume) { skipped++; finished++; continue }
        setUploading({ index: finished + 1, total: files.length, name: prettyName(file) })
        const form = new FormData(); form.append('file', file, prettyName(file)); form.append('sha256', hash)
        const result = await request<{ status: string }>(`/batches/${currentId}/uploads`, { method: 'POST', body: form })
        if (result.status === 'duplicate_skipped') skipped++; else queued++
        known.add(hash); finished++
      }
    }
    try {
      const results = await Promise.allSettled(Array.from({ length: Math.min(settings.concurrent_uploads || 3, files.length) }, uploadWorker))
      const failed = results.find(item => item.status === 'rejected')
      if (failed?.status === 'rejected') throw new Error(failed.reason.message + ' Uploaded files were saved. Use Resume upload to continue.')
    } finally { setUploading(null) }
    setMessage(`${queued} new files queued${skipped ? ` · ${skipped} already uploaded` : ''}.`)
    setFiles([]); setExternalConsent(false); setFree(false)
    if (currentId === batchId) await refreshBatch()
  }

  async function downloadWorkbook() {
    if (!batchId) return
    const response = await fetch(`${API}/batches/${batchId}/workbook?include_issues=false&partial=true`)
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || 'The workbook could not be created yet.')
    const url = URL.createObjectURL(await response.blob())
    const anchor = document.createElement('a'); anchor.href = url
    anchor.download = 'historical-document-draft-results-unverified.xlsx'; anchor.click()
    URL.revokeObjectURL(url)
  }

  async function downloadIssues() {
    if (!batchId) return
    const response = await fetch(`${API}/batches/${batchId}/issues.csv`)
    if (!response.ok) throw new Error('Issue report is not available.')
    const url = URL.createObjectURL(await response.blob()); const anchor = document.createElement('a')
    anchor.href = url; anchor.download = 'historical-document-issues.csv'; anchor.click(); URL.revokeObjectURL(url)
  }

  async function batchAction(action: 'pause' | 'cancel' | 'retry' | 'resume') {
    if (!batchId) return
    let query = ''
    if (action === 'resume') {
      const params = new URLSearchParams()
      if (batch?.status === 'paused_quota') params.set('acknowledge_quota', 'true')
      if (batch?.status && ['paused', 'paused_quota'].includes(batch.status) && batch.project && budget > batch.project.budget && free) {
        params.set('budget', String(budget)); params.set('free_usage_confirmed', 'true')
      }
      const text = params.toString()
      if (text) query = '?' + text
    }
    await request('/batches/' + encodeURIComponent(batchId) + '/' + action + query, { method: 'POST' })
    await refreshBatch()
    setMessage({ pause: 'Batch stopped. Remaining images stay queued; press Resume to continue.', cancel: 'Queued processing has been cancelled.', retry: 'Unsuccessful documents have been queued for retry.', resume: 'Batch resumed from the next unprocessed image.' }[action])
  }

  async function loadHistory() {
    const data = await request<{ batches: HistoryEntry[] }>('/batches'); setHistory(data.batches); setPage('history')
  }
  async function resumeHistoryBatch(entry: HistoryEntry) {
    const id = encodeURIComponent(entry.id)
    if (entry.status === 'partial') await request(`/batches/${id}/retry`, { method: 'POST' })
    else await request(`/batches/${id}/resume?acknowledge_quota=true`, { method: 'POST' })
    await loadHistory()
    setMessage('Batch resumed. Open it to see progress.')
  }
  async function stopHistoryBatch(id: string) {
    await request(`/batches/${encodeURIComponent(id)}/pause`, { method: 'POST' })
    await loadHistory()
    setMessage('Batch stopped. Open it or press Resume when ready.')
  }

  async function openSettings() {
    await refreshSettings()
    const current = await request<Settings>('/settings'); setSettings(current); setSettingsDraft(current); setConnectionMessage(''); setSettingsOpen(true)
  }

  async function saveSettings() {
    if (!settingsDraft) return
    setSettingsBusy(true); setConnectionMessage('')
    try {
      const data = await request<Settings>('/settings', {
        method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({
          primary_model: settingsDraft.primary_model, fallback_model: settingsDraft.fallback_model, primary_provider: settingsDraft.primary_provider,
          max_concurrency: settingsDraft.max_concurrency, requests_per_minute: settingsDraft.requests_per_minute,
          processing_mode: 'automatic', enable_fallback_model: settingsDraft.enable_fallback_model,
        }),
      })
      if (data.primary_model !== settings?.primary_model || data.fallback_model !== settings?.fallback_model || data.enable_fallback_model !== settings?.enable_fallback_model) setExternalConsent(false)
      setSettings(data); setSettingsDraft(data); setConnectionMessage('Settings saved to the local backend.')
    } catch (reason) { setConnectionMessage(reason instanceof Error ? reason.message : 'Settings could not be saved.') }
    finally { setSettingsBusy(false) }
  }

  async function testConnection() {
    if (settings?.verified_models && !window.confirm('Send a live test request to the selected account? Continue only if free usage is available.')) return
    setSettingsBusy(true); setConnectionMessage('Testing the selected provider...')
    const selected = settingsDraft?.primary_model
    const endpoint = selected && selected !== 'auto' ? '/provider/test?model=' + encodeURIComponent(selected) : '/provider/test'
    try {
      const result = await request<{ model: string; usage?: { total_tokens?: number } }>(endpoint, { method: 'POST' })
      setConnectionMessage(`Connected to ${result.model}. ${result.usage?.total_tokens ? `${result.usage.total_tokens} tokens used.` : ''}`); await refreshSettings()
    } catch (reason) { setConnectionMessage(reason instanceof Error ? reason.message : 'Connection test failed.'); await refreshSettings() }
    finally { setSettingsBusy(false) }
  }

  async function resumeProvider() {
    await request('/provider/resume', { method: 'POST' }); await refreshSettings(); setMessage('Processing queue resumed.')
  }

  const setDraft = (key: keyof Settings, value: string | number | boolean) => setSettingsDraft(current => current ? ({ ...current, [key]: value }) : current)
  function chooseProvider(value: string) {
    const name = value as Settings['primary_provider']
    setDraft('primary_provider', name)
    if (name === 'auto') { setDraft('primary_model', 'auto'); return }
    const entry = settings?.providers?.find(item => item.provider === name)
    const model = entry?.models?.find(item => item.capability === 'vision')?.id
      || (name === 'gemini' ? 'gemini-3.5-flash-lite' : name === 'groq' ? 'qwen/qwen3.8-27b' : 'qwen/qwen4-35b-a3b')
    setDraft('primary_model', `${name}:${model}`)
  }

  const visibleDocs = batch?.documents || []
  const pageIssues = visibleDocs.filter(doc => doc.error)
  const hasIssues = !!batch && (batch.counts.failed + batch.counts.unresolved + batch.counts.cancelled > 0 || records.some(row => row._unresolved_reason))

  return <div className="app-frame">
    <header className="topbar">
      <button className="brand" onClick={() => setPage('dashboard')} aria-label="Historical Document AI Lite home"><span className="brand-mark"><BookOpenText size={20} /></span><span><b>Archive</b><small>DOCUMENT AI LITE</small></span></button>
      <nav className="top-nav" aria-label="Main navigation">
        <button className={page === 'dashboard' ? 'nav-active' : ''} onClick={() => setPage('dashboard')}><Activity size={16} /> Dashboard</button>
        <button className={page === 'history' ? 'nav-active' : ''} onClick={() => void runTask(loadHistory)}><History size={16} /> Batch history</button>
      </nav>
      <div className="top-actions">
        <div className={`connection-chip ${connected && settings?.api_key_configured ? 'connected' : 'disconnected'}`}><span className="connection-dot" />{!connected ? 'API offline' : settings?.api_key_configured ? 'Provider configured' : 'Provider not configured'}</div>
        <button className="icon-button" onClick={() => void openSettings()} aria-label="Open settings"><SettingsIcon size={18} /></button>
        <div className="avatar">AI</div>
      </div>
    </header>

    <main className="page-wrap">
      {page === 'dashboard' ? <>
        <section className="hero-row"><div><div className="kicker"><Sparkles size={14} /> HISTORICAL DOCUMENT EXTRACTION</div><h1>From archive to <span>organized records.</span></h1><p>Drop scans and extract with the built-in P14_042 format — no guideline upload needed.</p></div><div className="hero-note"><ShieldCheck size={18} /><span>Guidelines compiled locally<br /><b>Cloud extraction uses configured keys only</b></span></div></section>

        {!connected && <div className="notice notice-error"><CloudOff size={18} /><div><b>Backend unavailable</b><span>Start the local API service to compile projects or access saved batches.</span></div></div>}
        {settings?.provider_paused && <div className="notice notice-warn"><AlertCircle size={19} /><div><b>Provider queue paused</b><span>Completed results are saved. Check the failed page for details, then resume when the service is available.</span></div><button className="button button-outline" onClick={() => void runTask(resumeProvider)}>Resume queue</button></div>}

        <div className="dashboard-grid">
          <div className="workflow-stack">
            <Projects locked={loading} onChange={p => { setProject(p); setExternalConsent(false); setFree(false); setSeries(p?.p14 ? (p.series_id || p.p14.series || '') : ''); setClientException(!!p?.client_exception_confirmed); setDoNotKeyException(!!(p?.do_not_key_exception || p?.built_in)); setTypeHint(''); setApprovedModels(null) }} />

            <section className="panel workflow-panel">
              <div className="panel-heading"><div className="step-badge">02</div><div><h2>Document images</h2><p>Results follow natural filename and page order.</p></div></div>
              <div className={`drop-zone ${dragging ? 'drop-zone-active' : ''}`} onDragOver={event => { event.preventDefault(); setDragging(true) }} onDragLeave={() => setDragging(false)} onDrop={onDrop}>
                <div className="upload-icon"><Upload size={21} /></div><div><b>Drop document scans here</b><span>JPG/PNG/WEBP/TIFF up to {settings?.max_image_mb || 100} MB; PDF up to {settings?.max_pdf_mb || 250} MB · {settings?.max_batch_files || 2000} files / {settings?.max_batch_mb || 20480} MB total</span></div>
                <div className="drop-buttons"><button className="button button-outline" onClick={() => fileInput.current?.click()}><FileImage size={15} /> Browse files</button><button className="button button-quiet" onClick={() => folderInput.current?.click()}><FolderOpen size={16} /> Choose folder</button></div>
                <input ref={fileInput} className="sr-only" type="file" accept={IMAGE_ACCEPT} multiple onChange={onFileChange} />
                <input ref={folderInput} className="sr-only" type="file" accept={IMAGE_ACCEPT} multiple onChange={onFileChange} />
              </div>
              {files.length > 0 && <div className="selection-summary"><div className="selection-main"><div className="selection-icon"><ImageIcon size={17} /></div><div><b>{files.length} file{files.length === 1 ? '' : 's'} selected</b><span>{formatBytes(totalBytes)} total · originals remain local</span></div></div><button className="text-button muted" onClick={() => setFiles([])}>Clear selection</button></div>}
              {(overCount || overSize || tooLargeInputs) && <div className="validation-note"><AlertCircle size={15} />{tooLargeInputs ? `An image exceeds ${settings?.max_image_mb} MB or a PDF exceeds ${settings?.max_pdf_mb} MB.` : overCount ? `Limit is ${settings?.max_batch_files} files.` : `Batch size exceeds ${settings?.max_batch_mb} MB.`}</div>}
              <fieldset className="projects options" disabled={loading}>
                {!!project?.p14 && <label>Batch / series ID (required)<input value={series} onChange={e => setSeries(e.target.value)} placeholder="e.g. 63448.IDX.016" /><small>Decides whether Mother Maiden Name and Doctype/Notes may be keyed (allow-list: {(project.p14.restricted_batch_prefixes || []).join(', ')}). Header Language is always keyed (fr for French).</small></label>}
                {!!project?.p14 && <label className="confirm"><input type="checkbox" checked={clientException} onChange={e => setClientException(e.target.checked)} /> Client confirmed an exception for the batch-restricted fields.</label>}
                {!!project?.p14 && <label className="confirm"><input type="checkbox" checked={doNotKeyException} onChange={e => setDoNotKeyException(e.target.checked)} /> Bypass the Appendix A DoNotKey filename-prefix exclusion for this batch (test only).</label>}
                {!!project?.guide.conditional_fields.length && <label>Batch series<input value={series} onChange={e => setSeries(e.target.value)} placeholder="Enter the full batch identifier" /><small>Conditional fields apply to {project.guide.prefixes.join(', ')}</small></label>}
                {!!project && !!Object.keys(project.guide.classification).length && <label>Expected document type<select value={typeHint} onChange={e => setTypeHint(e.target.value)}>
                  <option value="">Classify each image</option>
                  {Object.keys(project.guide.classification).map(t => <option key={t}>{t}</option>)}
                </select></label>}
                <label>Maximum requests, including retries<input type="number" min={1} max={10000} value={budget || ''} onChange={e => { setBudget(Number(e.target.value)); setFree(false) }} /></label>
                <ModelPool verified={verified} selected={models} max={maximum} candidates={allCandidates}
                  batch={batch?.project ? batch.batch_id : undefined} pool={batch?.project ? JSON.parse(batch.project.models) : undefined}
                  eta={batch?.eta_seconds} mode={mode} setMode={setMode}
                  automatic={autoRoute} setAutomatic={setAutomatic} fallback={autoRetry} setFallback={setFallback}
                  select={next => { setApprovedModels(next); setFree(false); setExternalConsent(false) }}
                  onChecked={async () => { setFree(false); setExternalConsent(false); setApprovedModels(null); await refreshSettings() }} />
                <label className="confirm"><input type="checkbox" checked={externalConsent} onChange={e => { setApprovedModels(models); setExternalConsent(e.target.checked) }} /> I authorize sending these scans and the approved field specification to {Array.from(new Set(models.map(m => m.split(':')[0]))).join(', ') || 'the configured providers'}. Only configured API keys are used.</label>
                <label className="confirm"><input type="checkbox" checked={free} onChange={e => setFree(e.target.checked)} /> I confirmed free usage for this request limit on all selected accounts.</label>
              </fieldset>
              <div className="mode-strip"><div className="mode-mark"><Sparkles size={16} /></div><div><b>Automatic AI processing</b><span>Guidelines compiled locally · extraction with configured keys only</span></div><span className="mode-selected"><Check size={13} /> Selected</span></div>
              {uploading && <div className="uploading-line"><LoaderCircle size={15} className="spin" /><span>Uploading {uploading.index} of {uploading.total}</span><b>{uploading.name}</b></div>}
              <div className="start-row"><button className="button button-primary start-button" onClick={() => void runTask(() => startBatch(false))} aria-describedby="start-reason" disabled={loading || !!startReason}><Sparkles size={17} />{loading ? 'Preparing extraction...' : 'Start extraction'}</button>{canResumeUpload && !!files.length && <button className="button button-outline" onClick={() => void runTask(() => startBatch(true))} disabled={loading || !!startReason}><RefreshCw size={15} /> Resume upload</button>}<span className="micro-copy"><ShieldCheck size={13} /> AI results are unverified</span></div>
              <div id="start-reason" className="micro-copy" aria-live="polite">{startReason}</div>
            </section>
          </div>

          <aside className="side-stack">
            <section className="panel status-panel"><div className="side-heading"><div><p className="eyebrow">PROVIDER</p><h2>Vision pool</h2></div><div className={`provider-indicator ${connected && settings?.api_key_configured ? 'on' : ''}`}>{connected && settings?.api_key_configured ? <Wifi size={16} /> : <CloudOff size={16} />}</div></div><div className="provider-model">{models.length ? models.length + ' selected for next batch' : 'Vision check required'}</div><p className="side-note">{settings?.configured_providers?.length ? 'Configured keys: ' + settings.configured_providers.join(', ') : 'Based on saved image tests and keys in .env'}</p><ProviderStatus configured={configuredProviders.length ? configuredProviders : (settings?.configured_providers || [])} states={batch?.quota?.providers} />{Object.entries(settings?.cooldowns || {}).map(([provider, secs]) => <p className="side-note" key={provider}>{provider} {secs > 31536000 ? 'disabled. Check access.' : `cooling down for ${secs}s`}</p>)}<button className="side-link" onClick={() => void openSettings()}>Connection and settings <ArrowRight size={14} /></button></section>
            <section className="panel progress-panel"><div className="side-heading"><div><p className="eyebrow">CURRENT BATCH</p><h2>{batch ? batch.status : 'Ready to begin'}</h2></div>{batch && <span className={`status-pill ${statusTone(batch.status)}`}>{batch.status}</span>}</div>
              {batch ? <><div className="progress-track" role="progressbar" aria-label="Batch progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={progress}><span style={{ width: `${progress}%` }} /></div><div className="progress-caption"><b>{doneCount} of {batch.total} pages</b><span>{progress}%</span></div><div className="metric-grid"><Metric label="Queued" value={batch.counts.queued} /><Metric label="Processing" value={batch.counts.processing} /><Metric label="Completed" value={batch.counts.complete} /><Metric label="Failed" value={batch.counts.failed} /><Metric label="Unresolved" value={batch.counts.unresolved} /><Metric label="Cancelled" value={batch.counts.cancelled || 0} /><Metric label="Excluded by guideline" value={batch.counts.excluded || 0} /></div><div className="time-stats"><div><Clock3 size={15} /><span>Elapsed</span><b>{formatDuration(batch.elapsed_seconds)}</b></div><div><Activity size={15} /><span>Throughput</span><b>{batch.throughput_per_minute ? `${batch.throughput_per_minute}/min` : 'Calculating'}</b></div><div><ArrowRight size={15} /><span>Est. remaining</span><b>{formatDuration(batch.eta_seconds)}</b></div></div>{batch.project && <div className="project-files"><span>{batch.project.series || 'Project batch'} {'\u00b7'} v{batch.project.version}</span><span>{(JSON.parse(batch.project.models) as string[]).join(' / ')}</span><span>{batch.project.used} of {batch.project.budget} requests used {'\u00b7'} {batch.project.duplicates} duplicate files</span></div>}<div className="batch-controls">
                {batch.waiting && <><p role="status">Waiting for capacity. {batch.waiting.reason} {batch.waiting.until ? 'Automatic retry after ' + new Date(batch.waiting.until * 1000).toLocaleString() : 'Check the provider settings and verify access.'}</p><button type="button" className="text-button" onClick={() => void runTask(resumeProvider)}>Recheck availability</button></>}
                {batch.status === 'paused_quota' && <p role="status">Paused after a provider limit. {batch.paused_reason}</p>}
                {batch.status === 'paused' && batch.paused_reason && <p role="status">{batch.paused_reason}</p>}
                {['queued', 'processing', 'waiting'].includes(batch.status) && <button className="button button-outline full-width" onClick={() => void runTask(() => batchAction('pause'))}>Stop batch</button>}
                {['paused', 'paused_quota'].includes(batch.status) && <button className="button button-outline full-width" disabled={!!batch.project && batch.project.used >= batch.project.budget && (budget <= batch.project.budget || !free)} onClick={() => void runTask(() => batchAction('resume'))}><RefreshCw size={15} /> {batch.project && budget > batch.project.budget && free ? 'Resume with ' + budget + ' requests' : 'Resume batch'}</button>}
                {batch.status === 'paused' && batch.project && batch.project.used >= batch.project.budget && <p>Raise the request cap and confirm available free usage to resume.</p>}
                {['queued', 'processing', 'waiting'].includes(batch.status) && <button className="button button-outline full-width" onClick={() => void runTask(() => batchAction('cancel'))}>Cancel queued work</button>}
                {batch.status === 'cancelled' && <button className="button button-outline full-width" onClick={() => void runTask(() => batchAction('resume'))}>Resume cancelled pages</button>}
                {!['cancelled', 'paused', 'paused_quota', 'waiting'].includes(batch.status) && (batch.counts.failed + batch.counts.unresolved) > 0 && <button className="button button-quiet full-width" onClick={() => void runTask(() => batchAction('retry'))}><RefreshCw size={14} /> Retry unsuccessful files</button>}</div></> : <div className="empty-progress"><div className="empty-ring"><Activity size={21} /></div><p>Progress will appear here<br />when a batch starts.</p><span>No statistics are shown until there is real processing data.</span></div>}
            </section>
            <section className="privacy-card"><LockKeyhole size={16} /><div><b>Local-first workflow</b><span>Guidelines are compiled locally. Cloud calls use only your configured API keys for image extraction.</span></div></section>
          </aside>
        </div>

        {batch && <section className="panel results-panel" id="batch-issues"><div className="results-heading"><div><div className="eyebrow">EXTRACTION OUTPUT</div><h2>Records <span>{records.length}</span></h2><p>Extracted values are generated by AI and have not been verified. Draft Excel includes every uploaded image; unresolved image numbers are highlighted in red.</p></div><div className="result-actions"><button className="button button-primary" onClick={() => void runTask(downloadWorkbook)} disabled={!batch.total} title="Includes every uploaded image; unresolved image numbers are highlighted in red."><Download size={15} /> Draft Excel</button><button className="button button-quiet" onClick={() => void runTask(downloadIssues)} disabled={!hasIssues}><FileText size={15} /> Issues CSV</button></div></div>
          <div className="results-toolbar"><div className="search-box"><Search size={16} /><input aria-label="Search extracted records" placeholder="Search records, names, dates…" value={query} onChange={e => setQuery(e.target.value)} />{query && <button onClick={() => setQuery('')} aria-label="Clear search"><X size={14} /></button>}</div><span>Showing {shownRecords.length} of {matchedRecords.length} matches</span></div>
          {pageIssues.length > 0 && <details className="more-fields" open>
            <summary>Pages needing attention ({pageIssues.length})</summary>
            {pageIssues.slice(0, 10).map(doc => <p key={doc.id}><b>{doc.source_name}{doc.page ? ' · Page ' + doc.page : ''}</b> — {doc.error}</p>)}
            {pageIssues.length > 10 && <p>Download Issues CSV for all affected pages.</p>}
          </details>}
          {records.length === 0 ? <div className="table-empty">{batch.counts.queued + batch.counts.processing > 0 && !settings?.provider_paused && <LoaderCircle size={20} className="spin" />}<span>{batch.status === 'complete' ? 'No keyable records on the processed pages.' : settings?.provider_paused ? 'Provider queue paused. Saved work is available.' : batch.status === 'partial' || batch.status === 'cancelled' || batch.status === 'paused_quota' ? 'No records saved. Check the batch issues.' : 'No records saved yet. Completed documents will appear here.'}</span></div>
            : matchedRecords.length === 0 ? <div className="table-empty"><Search size={19} /><span>No records match “{query}”.</span></div>
              : <div className="records-wrap"><table className="records-table"><thead><tr><th>Source</th><th>Page</th>{dynamicFields.slice(0, 8).map(field => <th key={field}>{field}</th>)}<th>Status</th><th>Inspect</th></tr></thead><tbody>{shownRecords.map((row, index) => {
                const doc = visibleDocs.find(item => item.source_name === recordSource(row) && item.page === (row._page ?? null))
                const unresolved = doc?.status === 'unresolved' || Boolean(row._unresolved_reason)
                return <tr key={`${recordSource(row)}-${String(row._page)}-${index}`}><td className="source-cell"><span className="source-icon"><FileImage size={14} /></span>{recordSource(row) || 'Document'}</td><td>{row._page == null ? '—' : String(row._page)}</td>{dynamicFields.slice(0, 8).map(field => <td key={field} title={recordValue(row[field])}>{recordValue(row[field])}</td>)}<td><span className={`status-pill ${unresolved ? 'warn' : 'good'}`}>{unresolved ? 'Unresolved' : 'Unverified'}</span></td><td><div className="inspect-actions">{doc && <button className="icon-button compact" aria-label={`View source image for ${recordSource(row)}`} onClick={() => setImageDocument(doc)}><Eye size={15} /></button>}<button className="text-button inspect-button" onClick={() => setSelectedRecord(row)}>Details</button></div></td></tr>
              })}</tbody></table>{matchedRecords.length > 100 && <div className="table-footer">Showing first 100 matches. Refine the search to narrow results.</div>}</div>}
        </section>}
      </> : <HistoryView entries={history} loading={loading} onRefresh={() => void runTask(loadHistory)}
        onOpen={id => { setBatchId(id); setPage('dashboard') }} onResume={entry => void runTask(() => resumeHistoryBatch(entry))}
        onStop={id => void runTask(() => stopHistoryBatch(id))} />}

      {(error || message) && <div className={`toast ${error ? 'toast-error' : 'toast-success'}`} role={error ? 'alert' : 'status'}>{error ? <AlertCircle size={16} /> : <Check size={16} />}<span>{error || message}</span><button onClick={() => { setError(''); setMessage('') }} aria-label="Dismiss notification"><X size={15} /></button></div>}
    </main>

    {quotaModalOpen && batch && <QuotaNotice batchId={batch.batch_id} quota={quota} completed={completedCount} remaining={remainingCount}
      paused={quotaPaused} onResume={async () => { await refreshBatch(); setDismissedQuota('') }}
      onDismiss={() => setDismissedQuota(quotaKey)} onViewDetails={() => { setDismissedQuota(quotaKey); document.getElementById('batch-issues')?.scrollIntoView({ behavior: 'smooth' }) }}
      onOpenSettings={() => { setDismissedQuota(quotaKey); void openSettings() }} />}

    {settingsOpen && settingsDraft && <div className="modal-backdrop" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) setSettingsOpen(false) }}><section className="modal settings-modal" role="dialog" aria-modal="true" aria-labelledby="settings-title"><div className="modal-head"><div><p className="eyebrow">LOCAL CONFIGURATION</p><h2 id="settings-title">Provider settings</h2></div><button className="icon-button" onClick={() => setSettingsOpen(false)} aria-label="Close settings"><X size={18} /></button></div><div className="connection-status"><span className={`connection-dot ${settings?.api_key_configured ? '' : 'offline'}`} /><div><b>{settings?.api_key_configured ? 'API key configured' : 'API key not configured'}</b><span>{settings?.api_key_configured ? 'Only providers with keys in .env are used. Key values stay in the backend and are never sent to this page. Restart the backend after editing .env.' : 'No enabled provider has a configured key. Add NVIDIA_API_KEY to the project .env, then restart the backend. Gemini and Groq also need their provider enable flags set.'}</span></div><button className="button button-outline small" onClick={() => void testConnection()} disabled={settingsBusy || !settings?.api_key_configured}>{settingsBusy ? 'Testing…' : 'Test connection'}</button></div>
      <label className="setting-label">Primary provider<select value={settingsDraft.primary_provider} onChange={e => chooseProvider(e.target.value)}><option value="auto">Automatic selection</option><option value="nvidia" disabled={!settings?.providers?.find(p => p.provider === 'nvidia')?.enabled || !settings?.providers?.find(p => p.provider === 'nvidia')?.credential_configured}>NVIDIA</option><option value="gemini" disabled={!settings?.providers?.find(p => p.provider === 'gemini')?.enabled || !settings?.providers?.find(p => p.provider === 'gemini')?.credential_configured}>Google Gemini</option><option value="groq" disabled={!settings?.providers?.find(p => p.provider === 'groq')?.enabled || !settings?.providers?.find(p => p.provider === 'groq')?.credential_configured}>Groq</option></select></label>
      <label className="setting-label">Primary vision model<input value={settingsDraft.primary_model} onChange={e => setDraft('primary_model', e.target.value)} /></label>
      <label className="setting-label">Fallback model<input value={settingsDraft.fallback_model} onChange={e => setDraft('fallback_model', e.target.value)} /></label>
      <div className="settings-row"><label className="setting-label">Max concurrency<input type="number" min={1} max={64} value={settingsDraft.max_concurrency} onChange={e => setDraft('max_concurrency', Number(e.target.value))} /></label><label className="setting-label">Requests per minute<input type="number" min={1} max={300} value={settingsDraft.requests_per_minute} onChange={e => setDraft('requests_per_minute', Number(e.target.value))} /></label></div>
      <label className="confirm"><input type="checkbox" checked={settingsDraft.enable_fallback_model} onChange={e => setDraft('enable_fallback_model', e.target.checked)} /> Retry with another configured provider when a page fails</label>
      <p className="micro-copy">Quota policy: {settings?.quota_exhaustion_policy || 'failover'}. Change QUOTA_EXHAUSTION_POLICY in .env and restart the backend.</p>
      {connectionMessage && <p className="connection-message" role="status">{connectionMessage}</p>}<div className="modal-actions"><button className="button button-quiet" onClick={() => setSettingsOpen(false)}>Close</button><button className="button button-primary" onClick={() => void saveSettings()} disabled={settingsBusy}>Save settings</button></div></section></div>}

    {selectedRecord && <div className="modal-backdrop" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) setSelectedRecord(null) }}><section className="modal detail-modal" role="dialog" aria-modal="true" aria-labelledby="record-title"><div className="modal-head"><div><p className="eyebrow">SOURCE EVIDENCE</p><h2 id="record-title">{recordSource(selectedRecord) || 'Extracted record'}</h2></div><button className="icon-button" onClick={() => setSelectedRecord(null)} aria-label="Close record details"><X size={18} /></button></div><div className="detail-grid">{Object.entries(selectedRecord).filter(([key]) => !key.startsWith('_')).map(([key, value]) => <div key={key}><span>{key}</span><b>{recordValue(value)}</b></div>)}</div>{Array.isArray(selectedRecord._evidence) && <div className="evidence-box"><b>Evidence excerpts</b>{(selectedRecord._evidence as string[]).length ? (selectedRecord._evidence as string[]).map((item, index) => <blockquote key={index}>{item}</blockquote>) : <span>No excerpt returned for this record.</span>}</div>}<div className="unverified-note"><ShieldCheck size={16} /> AI-generated · Unverified · {String(selectedRecord._provider || '')} {String(selectedRecord._model || '')}</div></section></div>}

    {imageDocument && batchId && <div className="modal-backdrop image-backdrop" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) setImageDocument(null) }}><section className="modal image-modal" role="dialog" aria-modal="true" aria-labelledby="image-title"><div className="modal-head"><div><p className="eyebrow">ORIGINAL SOURCE</p><h2 id="image-title">{imageDocument.source_name}{imageDocument.page ? ` · page ${imageDocument.page}` : ''}</h2></div><button className="icon-button" onClick={() => setImageDocument(null)} aria-label="Close image preview"><X size={18} /></button></div><img src={`${API}/batches/${batchId}/documents/${imageDocument.id}/image`} alt={`Source document ${imageDocument.source_name}`} /></section></div>}
  </div>
}

function Metric({ label, value }: { label: string; value: number }) { return <div className="metric"><span>{label}</span><b>{value}</b></div> }

function HistoryView({ entries, loading, onRefresh, onOpen, onResume, onStop }: { entries: HistoryEntry[]; loading: boolean; onRefresh: () => void; onOpen: (id: string) => void; onResume: (entry: HistoryEntry) => void; onStop: (id: string) => void }) {
  return <section className="panel history-panel"><div className="history-heading"><div><p className="eyebrow">LOCAL BATCH RECORDS</p><h1>Batch history</h1><p>Recent extraction batches saved in this workspace. Incomplete batches can be resumed here.</p></div><button className="button button-outline" onClick={onRefresh} disabled={loading}><RefreshCw size={15} /> Refresh</button></div>{!entries.length ? <div className="history-empty"><History size={24} /><b>No batches yet</b><span>New extraction runs will appear here.</span></div> : <div className="history-table-wrap"><table className="history-table"><thead><tr><th>Created</th><th>Batch</th><th>Status</th><th>Pages</th><th>Completed</th><th>Failed</th><th></th></tr></thead><tbody>{entries.map(entry => {
    const active = ['queued', 'processing', 'waiting'].includes(entry.status)
    const resumable = ['paused', 'paused_quota', 'cancelled'].includes(entry.status)
      || (entry.status === 'partial' && entry.failed + entry.unresolved > 0)
    return <tr key={entry.id}><td>{new Date(`${entry.created_at.replace(' ', 'T')}Z`).toLocaleString()}</td><td><code>{entry.id.slice(0, 8)}</code></td><td><span className={`status-pill ${statusTone(entry.status)}`}>{entry.status}</span>{entry.status === 'paused_quota' || (entry.quota_events || 0) > 0 ? <span className="status-pill warn" title="A provider limit was reached">Quota limit</span> : null}</td><td>{entry.total}</td><td>{entry.complete + entry.unresolved}</td><td>{entry.failed}</td><td>{active && <button className="button button-outline small" onClick={() => onStop(entry.id)}>Stop</button>}{resumable && <button className="button button-outline small" onClick={() => onResume(entry)}><RefreshCw size={14} /> Resume</button>}<button className="button button-quiet small" onClick={() => onOpen(entry.id)}>Open batch <ArrowRight size={14} /></button></td></tr>
  })}</tbody></table></div>}</section>
}
