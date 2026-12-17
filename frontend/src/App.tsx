import { ModelPool } from './Performance'
import { DeleteSavedItem } from './DeleteSavedItem'
import { Projects, type Profile } from './Projects'
import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent, type DragEvent } from 'react'
import { sha256 } from '@noble/hashes/sha2.js'
import {
  Activity, AlertCircle, ArrowDownToLine, ArrowLeft, ArrowRight, BadgeCheck, BookOpenText,
  Check, ChevronDown, CircleHelp, Clock3, CloudOff, Download, Eye, FileImage, FileSpreadsheet,
  FileText, FolderOpen, History, Image as ImageIcon, LoaderCircle, LockKeyhole, RefreshCw,
  Search, Settings as SettingsIcon, ShieldCheck, Sparkles, Upload, Wifi, X,
} from 'lucide-react'
import { filterRecords, formatBytes, formatDuration, recordFields, recordValue, type RecordRow } from './utils'

type Field = { name: string; type: string; required: boolean; description?: string; output_column?: string | null; [key: string]: unknown }
type Spec = { adjacent_record_key?:string|null; allow_empty_records?:boolean; inspection_warnings?:string[]; fields: Field[]; rules: string[]; multiple_records_per_image: boolean; nested_and_repeating: boolean; missing_value?: unknown; language_policy?: string; [key: string]: unknown }
type DocumentRow = { id: string; source_name: string; page: number | null; status: string; attempts: number; error?: string }
type Batch = { waiting?:{until:number|null;reason:string};updated_at?:string;project?:{models:string;project_id:string;version:number;budget:number;used:number;duplicates:number;series:string}; batch_id: string; status: string; total: number; uploaded_bytes: number; counts: Record<string, number>; documents: DocumentRow[]; elapsed_seconds: number; eta_seconds: number | null; throughput_per_minute: number }
type Usage = { requests_with_usage: number; prompt_tokens: number; completion_tokens: number; total_tokens: number }
type Settings = { enable_all_verified_models?:boolean;automatic?:boolean;max_approved_models?:number;verified_models?:string[];cooldowns?:Record<string,number>; api_key_configured: boolean; primary_provider: 'auto'|'nvidia'|'gemini'|'groq'; primary_model: string; fallback_model: string; max_concurrency: number; requests_per_minute: number; processing_mode: string; enable_fallback_model: boolean; provider_paused: boolean; max_batch_files: number; max_batch_mb: number; max_guideline_mb:number; max_template_mb:number; max_image_mb:number; max_pdf_mb:number; concurrent_uploads:number; min_free_disk_gb:number; usage: Usage; providers?:Array<{provider:string;enabled:boolean;credential_configured:boolean;verified:boolean;models?:Array<{id:string;capability:string;use:string;check_status:string}>}> }
type SavedGuideline = { spec_id:string; source_name:string; created_at:string; project?:string|null; field_count:number; review_required:boolean }
type Interpretation = { spec_id:string; spec:Spec; revision?:string; review_required?:boolean }
type GuidelineJob={job_id:string;revision?:string;review_required?:boolean;status:string;stage:string;percent:number;detail:string;error?:string;failed_stage?:string;model?:string;section?:string;http_status?:number;attempts?:number;completed_sections?:number;quota_exhausted?:boolean;spec_id?:string;cached?:boolean;spec?:Spec;json_schema?:unknown;project_ids?:string[]}
type GuidelineCoverage={worksheets_discovered?:number;worksheets_interpreted?:number;unique_images_discovered?:number;images_analyzed?:number;image_placements?:number;images_reused?:number;images_excluded?:Array<{media:string;reason:string}>;unresolved_visuals?:string[];unresolved_project_sections?:string[];conflicts?:string[];complete?:boolean}
type HistoryEntry = { id: string; status: string; total: number; created_at: string; complete: number; failed: number; unresolved: number; queued: number; processing: number }

const API = '/api'
const IMAGE_ACCEPT = '.jpg,.jpeg,.png,.webp,.tif,.tiff,.pdf'

export function validGuidelineJobId(jobId: unknown): string {
  const normalized=typeof jobId==='string'?jobId.trim():''
  if (!normalized || ['undefined','null','upload'].includes(normalized.toLowerCase())) {
    throw new Error('The guideline job identifier is missing or invalid. Start guideline interpretation again.')
  }
  return normalized
}

export function guidelineJobPath(jobId: unknown, action = ''): string {
  return `/guidelines/jobs/${encodeURIComponent(validGuidelineJobId(jobId))}${action ? `/${action}` : ''}`
}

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
  if (status === 'unresolved' || status === 'partial') return 'warn'
  return 'active'
}

export default function App() {
  const [page, setPage] = useState<'dashboard'|'history'>('dashboard')
  const [settings, setSettings] = useState<Settings | null>(null)
  const [settingsDraft, setSettingsDraft] = useState<Settings | null>(null)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [settingsBusy, setSettingsBusy] = useState(false)
  const [connectionMessage, setConnectionMessage] = useState('')
  const [connected, setConnected] = useState(false)
  const [library, setLibrary] = useState<SavedGuideline[]>([])
  const [libraryError, setLibraryError] = useState('')
  const [revision, setRevision] = useState('')
  const [reviewRequired, setReviewRequired] = useState(false)
  const [reviewed, setReviewed] = useState(false)
  const [rulesDirty, setRulesDirty] = useState(false)
  const [bindings, setBindings] = useState<(string|null)[]>([])
  const [templateHash, setTemplateHash] = useState('')
  const [omitOptional, setOmitOptional] = useState(false)
  const [guide, setGuide] = useState<File | null>(null)
  const guidelineJobId=useRef<string|null>(sessionStorage.getItem('historical-ai-guideline-job'))
  const [guidelineJob,setGuidelineJob]=useState<GuidelineJob|null>(()=>{
    const jobId=sessionStorage.getItem('historical-ai-guideline-job')
    return jobId ? {job_id:jobId,status:'queued',stage:'queued',percent:5,detail:'Reconnecting to saved guideline interpretation.'} : null
  })
  const [projectChoice,setProjectChoice]=useState('')
  const guidelineXhr=useRef<XMLHttpRequest|null>(null)
  const [project,setProject] = useState<Profile|null>(null)
  const [budget,setBudget] = useState(10)
  const [testModel,setTestModel]=useState('')
  const [testConsent,setTestConsent]=useState(false)
  const [typeHint,setTypeHint]=useState('')
  const [series,setSeries] = useState('')
  const [approvedModels,setApprovedModels] = useState<string[]|null>(null)
  const [automatic,setAutomatic] = useState<boolean|null>(null)
  const [fallback,setFallback] = useState<boolean|null>(null)
  const [mode,setMode] = useState('maximum')
  const [free,setFree] = useState(false)
  const [legacy,setLegacy] = useState(false)
  const projectMode=!!settings?.verified_models&&!legacy
  const verified=settings?.verified_models||[]
  const maximum=settings?.max_approved_models??32
  const models=approvedModels??verified.slice(0,settings?.enable_all_verified_models===false?1:maximum)
  const autoRoute=automatic??settings?.automatic??true
  const autoRetry=fallback??settings?.enable_fallback_model??true
  const allCandidates=(settings?.providers||[]).filter(p=>p.enabled&&p.credential_configured).flatMap(p=>(p.models||[]).map(m=>p.provider+':'+m.id))
  const candidates=(settings?.providers||[]).filter(p=>p.enabled&&p.credential_configured).flatMap(p=>p.models?.filter(m=>m.capability==='vision').map(m=>p.provider+':'+m.id)||[])
  const [externalConsent, setExternalConsent] = useState(false)
  const [schemaDraft, setSchemaDraft] = useState<string|null>(null)
  const [specId, setSpecId] = useState('')
  const [spec, setSpec] = useState<Spec | null>(null)
  const [template, setTemplate] = useState<File | null>(null)
  const [templateInfo, setTemplateInfo] = useState<{sheets:Array<{name:string;headers:string[]}>}|null>(null)
  const [files, setFiles] = useState<File[]>([])
  const [batchId, setBatchId] = useState(localStorage.getItem('historical-ai-batch') || '')
  const activeBatchId=useRef(batchId)
  activeBatchId.current=batchId
  const [uploadBatchId, setUploadBatchId] = useState('')
  const [batch, setBatch] = useState<Batch | null>(null)
  const resultState=useRef('')
  const [records, setRecords] = useState<RecordRow[]>([])
  const [history, setHistory] = useState<HistoryEntry[]>([])
  const [query, setQuery] = useState('')
  const [selectedRecord, setSelectedRecord] = useState<RecordRow | null>(null)
  const [imageDocument, setImageDocument] = useState<DocumentRow | null>(null)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [uploading, setUploading] = useState<{index:number;total:number;name:string}|null>(null)
  const [dragging, setDragging] = useState(false)
  const fileInput = useRef<HTMLInputElement>(null)
  const folderInput = useRef<HTMLInputElement>(null)

  useEffect(() => { folderInput.current?.setAttribute('webkitdirectory', ''); folderInput.current?.setAttribute('directory', '') }, [])

  const refreshLibrary = useCallback(async () => {
    try {
      const data=await request<{guidelines:SavedGuideline[]}>('/guidelines')
      setLibrary(data.guidelines || [])
      setLibraryError('')
    } catch {
      setLibraryError('Could not load saved guidelines. Check the local API and refresh the list.')
    }
  }, [])
  useEffect(()=>{ void refreshLibrary() },[refreshLibrary])

  const refreshSettings = useCallback(async () => {
    try { setSettings(await request<Settings>('/settings')); setConnected(true) }
    catch { setConnected(false) }
  }, [])

  const refreshBatch = useCallback(async () => {
    if (!batchId) return
    try {
      const next = await request<Batch>(`/batches/${batchId}`)
      if(activeBatchId.current!==batchId)return
      setBatch(next)
      const stamp=JSON.stringify([batchId,next.updated_at,next.counts,next.project?.duplicates,next.project?.used])
      if(resultState.current===stamp)return
      const data = await request<{rows:RecordRow[];verified:boolean}>(`/batches/${batchId}/results`)
      if(activeBatchId.current===batchId){setRecords(data.rows);resultState.current=stamp}
    } catch { /* retain last known batch state during temporary disconnects */ }
  }, [batchId])

  useEffect(() => { void refreshSettings() }, [refreshSettings])
  useEffect(() => {
    const jobId=guidelineJobId.current
    if (!jobId) return
    void watchGuidelineJob(jobId).catch(reason=>setError(reason instanceof Error?reason.message:'Could not reconnect to guideline interpretation.'))
  // Reconnect to the persistent id captured at mount; polling itself owns its lifecycle.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  useEffect(() => {
    if (!batchId) return
    localStorage.setItem('historical-ai-batch', batchId)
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
      incoming.filter(file=>IMAGE_ACCEPT.split(',').some(ext=>file.name.toLowerCase().endsWith(ext))).forEach(file => unique.set(`${prettyName(file)}:${file.size}:${file.lastModified}`, file))
      return [...unique.values()]
    })
  }
  function onFileChange(event: ChangeEvent<HTMLInputElement>) {
    mergeFiles(Array.from(event.target.files || [])); event.target.value = ''
  }
  function onDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault(); setDragging(false); mergeFiles(Array.from(event.dataTransfer.files || []))
  }
  const totalBytes = useMemo(() => files.reduce((sum, file) => sum + file.size, 0), [files])
  const previewHeaders = useMemo(() => templateInfo?.sheets.flatMap(sheet => sheet.headers.filter(Boolean).map(header => ({ value: `${sheet.name}!${header}`, label: `${sheet.name} · ${header}` }))) || [], [templateInfo])
  const dynamicFields = useMemo(() => recordFields(records), [records])
  const matchedRecords = useMemo(() => filterRecords(records, query), [records, query])
  const shownRecords = matchedRecords.slice(0, 100)
  const doneCount = batch ? batch.counts.complete + batch.counts.failed + batch.counts.unresolved + batch.counts.cancelled + (batch.counts.excluded||0) : 0
  const progress = batch?.total ? Math.min(100, Math.round(doneCount / batch.total * 100)) : 0
  const remainingQuota = batch?.counts.queued || 0
  const overSize = !!settings && totalBytes > settings.max_batch_mb * 1024 * 1024
  const overCount = !!settings && files.length > settings.max_batch_files
  const tooLargeGuide=!!guide&&!!settings&&guide.size>settings.max_guideline_mb*1024*1024
  const tooLargeTemplate=!!template&&!!settings&&template.size>settings.max_template_mb*1024*1024
  const tooLargeInputs=!!settings&&files.some(file=>file.size>(file.name.toLowerCase().endsWith('.pdf')?settings.max_pdf_mb:settings.max_image_mb)*1024*1024)
  const guidelineCoverage=spec?.coverage as GuidelineCoverage|undefined
  const selectedGuide = library.find(item=>item.spec_id===specId)
  const mappedColumns = bindings.filter((column):column is string=>!!column)
  const missingRequired = spec?.fields.filter((field,i)=>field.required&&!bindings[i]) || []
  const missingOptional = spec?.fields.filter((field,i)=>!field.required&&!bindings[i]) || []
  const mappingProblem = !template ? ''
    : !templateInfo ? 'Inspect the Excel template using Suggest mappings.'
    : missingRequired.length ? 'Map required fields including '+missingRequired.slice(0,3).map(field=>field.name).join(', ')+'.'
    : !mappedColumns.length ? 'Map at least one field to a template column.'
    : mappedColumns.some(column=>previewHeaders.filter(h=>h.value===column).length!==1)
      || new Set(mappedColumns).size!==mappedColumns.length ? 'Use a distinct, unambiguous column for every mapped field.'
    : missingOptional.length&&!omitOptional ? 'Map the remaining optional fields or confirm leaving them out.'
    : ''
  const startReason = projectMode ? (
    !project ? 'Choose an approved project first.'
    : !connected ? 'Connect the local API.'
    : !models.length ? 'Select a verified vision model.'
    : models.some(m=>!verified.includes(m)) ? 'Review models that require verification.'
    : project.guide.conditional_fields.length && !series.trim() ? 'Enter the batch series to apply conditional rules.'
    : !files.length ? 'Select images or a folder.'
    : overSize||overCount||tooLargeInputs ? 'Reduce the selection to the displayed limits.'
    : !budget||budget<1||budget>10000 ? 'Enter a request limit from 1 to 10000.'
    : !externalConsent||!free ? 'Confirm cloud permission and free usage.'
    : ''
  ) : schemaDraft!==null ? 'Save or discard the advanced schema edits first.'
    : rulesDirty ? 'Save the changed guideline rules before starting.'
    : reviewRequired&&!reviewed ? 'Review the guideline warnings before starting.'
    : !connected ? 'Connect the local API first.'
    : !settings?.api_key_configured || settings.primary_model==='auto' ? 'Configure an available vision provider in settings.'
    : settings.provider_paused ? 'Resume the provider queue first.'
    : !externalConsent ? 'Confirm authorization for cloud processing.'
    : !specId || !spec?.fields?.length ? 'Select a saved guideline or interpret a new one.'
    : overCount||overSize||tooLargeGuide||tooLargeInputs||tooLargeTemplate ? 'Reduce the selection to the displayed limits.'
    : mappingProblem ? mappingProblem
    : !files.length ? 'Select at least one supported document.'
    : ''
  const canResumeUpload=!!batchId&&(projectMode
    ? !!project&&batch?.batch_id===batchId&&batch?.project?.project_id===project.project_id&&batch.project.version===project.version
      && batch.project.series===series.trim()&&JSON.stringify(JSON.parse(batch.project.models))===JSON.stringify(models)
    : uploadBatchId===batchId)
  const guidelinePaused=guidelineJob?.status==='paused'
  const guidelineRunning=!!guidelineJob&&['queued','processing','uploading'].includes(guidelineJob.status)

  const [runningSeconds, setRunningSeconds]=useState(0)
  useEffect(()=>{
    setRunningSeconds(0)
    if(!guidelineRunning)return
    const start=Date.now()
    const timer=window.setInterval(()=>setRunningSeconds(Math.floor((Date.now()-start)/1000)),1000)
    return ()=>window.clearInterval(timer)
  },[guidelineRunning,guidelineJob?.stage,guidelineJob?.detail])

  function prepareNextBatch(){
    setFiles([])
    setTemplate(null)
    resetMappings()
    setExternalConsent(false)
    setReviewed(false)
    setGuidelineJob(null)
    setError('')
    setMessage('Guideline retained. Select a new workbook and images. Your previous results are in Batch history.')
    setBatchId('')
    localStorage.removeItem('historical-ai-batch')
    setBatch(null)
    setRecords([])
    setQuery('')
  }

  function resetMappings(){
    setTemplateInfo(null)
    setBindings([])
    setTemplateHash('')
    setOmitOptional(false)
    setUploadBatchId('')
  }

  function acceptInterpretation(data:Interpretation){
    setSpecId(data.spec_id)
    setSpec(data.spec)
    setRevision(data.revision||'')
    setReviewRequired(data.review_required??((data.spec.coverage as GuidelineCoverage|undefined)?.complete===false))
    setReviewed(false)
    setRulesDirty(false)
    setSchemaDraft(null)
    resetMappings()
  }

  async function loadGuideline(id:string){
    selectGuideline(null)
    if(!id)return
    const data=await request<Interpretation>('/guidelines/'+encodeURIComponent(id))
    if(data.spec_id!==id||!data.spec?.fields?.length||!data.revision)throw new Error('This saved guideline is incomplete. Refresh the list.')
    acceptInterpretation(data)
    setMessage('Saved rules loaded locally. Choose your Excel template and documents.')
  }

  async function deleteGuideline(){
    if(!specId||!revision)return
    await request('/guidelines/'+encodeURIComponent(specId),{method:'DELETE',headers:{'If-Match':revision}})
    setLibrary(rows=>rows.filter(item=>item.spec_id!==specId))
    selectGuideline(null)
    setMessage('Saved guideline deleted. Existing batches are unchanged.')
    await refreshLibrary()
  }

  function selectGuideline(file: File | null) {
    sessionStorage.removeItem('historical-ai-guideline-job')
    guidelineJobId.current=null
    setGuidelineJob(null)
    setGuide(file)
    setRulesDirty(false)
    setReviewRequired(false)
    setReviewed(false)
    setRevision('')
    resetMappings()
    setSchemaDraft(null)
    setSpec(null)
    setExternalConsent(false)
    setSpecId('')
    setMessage('')
    setError(file&&settings&&file.size>settings.max_guideline_mb*1024*1024?`Guideline exceeds ${settings.max_guideline_mb} MB.`:'')
  }

  async function interpretGuidelines() {
    if (!guide) throw new Error('Choose the client guideline file first.')
    if (!externalConsent) throw new Error('Confirm permitted public or synthetic data before sending guideline content to a cloud provider.')
    const form = new FormData(); form.append('file', guide); form.append('external_processing_authorized','true')
    const started=await new Promise<{job_id:string}>((resolve,reject)=>{
      const xhr=new XMLHttpRequest();guidelineXhr.current=xhr;xhr.open('POST',`${API}/guidelines/interpret`)
      xhr.upload.onprogress=event=>setGuidelineJob({job_id:'upload',status:'uploading',stage:'uploading',percent:event.lengthComputable?Math.round(event.loaded/event.total*100):0,detail:'Uploading guideline'})
      xhr.onerror=()=>reject(new Error('Guideline upload failed. Check the local API connection.'))
      xhr.onabort=()=>reject(new Error('Guideline upload cancelled.'))
      xhr.onload=()=>{
        try {
          const body=JSON.parse(xhr.responseText||'{}')
          if(xhr.status<200||xhr.status>=300)reject(new Error(body.detail||`Upload failed (${xhr.status})`))
          else resolve({job_id:validGuidelineJobId(body.job_id)})
        } catch(reason) {
          reject(reason instanceof SyntaxError?new Error('The upload did not return a valid job. Please try again.'):reason)
        }
      }
      xhr.send(form)
    }).catch(reason=>{setGuidelineJob(null);throw reason}).finally(()=>{guidelineXhr.current=null})
    const persistentJobId=started.job_id
    guidelineJobId.current=persistentJobId
    sessionStorage.setItem('historical-ai-guideline-job',persistentJobId)
    setGuidelineJob({job_id:persistentJobId,status:'queued',stage:'queued',percent:5,detail:'Guideline uploaded locally.'})
    await watchGuidelineJob(persistentJobId)
  }

  async function watchGuidelineJob(jobId:string){
    jobId=validGuidelineJobId(jobId)
    guidelineJobId.current=jobId
    for(;;){
      const path=guidelineJobPath(jobId)
      let job:GuidelineJob
      try { job=await request<GuidelineJob>(path) }
      catch (reason) {
        if(guidelineJobId.current!==jobId)return
        const missing=reason instanceof Error && /job not found/i.test(reason.message)
        const detail=missing ? 'This job expired after a restart. Select the same file and project to reuse compatible saved sections.'
          : 'Could not reach the guideline job. Reconnect to the local API and reload to check progress.'
        if(missing){sessionStorage.removeItem('historical-ai-guideline-job');guidelineJobId.current=null}
        setGuidelineJob({job_id:jobId,status:'failed',stage:'polling',percent:0,error:detail,detail})
        throw new Error(detail)
      }
      if(guidelineJobId.current!==jobId)return
      setGuidelineJob({...job,job_id:jobId})
      if(job.status==='failed'){sessionStorage.removeItem('historical-ai-guideline-job');guidelineJobId.current=null;throw new Error(`${job.error||'Guideline interpretation failed.'}${job.quota_exhausted?' Provider quota is exhausted; completed work remains saved.':''}`)}
      if(job.status==='paused')return
      if(job.status==='cancelled'){sessionStorage.removeItem('historical-ai-guideline-job');guidelineJobId.current=null;throw new Error('Guideline interpretation was cancelled.')}
      if(job.status==='awaiting_selection'){setProjectChoice('');return}
      if((job.status==='ready'||job.status==='ready_with_warnings')&&job.spec&&job.spec_id){
        sessionStorage.removeItem('historical-ai-guideline-job')
        guidelineJobId.current=null
        acceptInterpretation({...job,spec:job.spec,spec_id:job.spec_id})
        setGuide(null)
        await refreshLibrary()
        setMessage(job.status==='ready_with_warnings'?'Saved locally. Review coverage warnings and conflicting instructions.':
          job.cached?'Loaded the cached guideline interpretation.':'Guideline saved. Reuse it from Saved guidelines for future batches.')
        return
      }
      await new Promise(resolve=>window.setTimeout(resolve,900))
    }
  }

  async function chooseGuidelineProject(){
    const jobId=validGuidelineJobId(guidelineJobId.current||guidelineJob?.job_id)
    const path=guidelineJobPath(jobId,'select-project')
    if(!externalConsent)throw new Error('Confirm cloud processing before continuing with this project.')
    if(!projectChoice)throw new Error('Select the applicable specification.')
    await request(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({project_id:projectChoice})})
    await watchGuidelineJob(jobId)
  }

  async function resumeGuideline(){
    if(!externalConsent)throw new Error('Confirm cloud processing before resuming guideline interpretation.')
    const jobId=validGuidelineJobId(guidelineJobId.current||guidelineJob?.job_id)
    const path=guidelineJobPath(jobId,'retry')
    await request(path,{method:'POST'})
    await watchGuidelineJob(jobId)
  }

  async function cancelGuideline(){
    if(guidelineXhr.current&&guidelineJob?.stage==='uploading'){guidelineXhr.current.abort();return}
    const jobId=guidelineJobId.current||guidelineJob?.job_id
    if(jobId&&jobId!=='upload'){await request(guidelineJobPath(jobId,'cancel'),{method:'POST'});if(guidelineJob?.status==='awaiting_selection')await watchGuidelineJob(jobId)}
  }

  async function inspectTemplate() {
    if (!template || !specId || !spec) throw new Error('Interpret the guideline before inspecting a template.')
    const form = new FormData(); form.append('spec_id', specId); form.append('file', template)
    resetMappings()
    const data = await request<{template:{sheets:Array<{name:string;headers:string[]}>};template_sha256:string;suggested_mappings:Array<{field:string;column:string|null}>}>('/templates/inspect', { method:'POST', body:form })
    setTemplateInfo(data.template)
    setTemplateHash(data.template_sha256)
    setBindings(spec.fields.map(field=>data.suggested_mappings.find(item=>item.field===field.name)?.column||null))
    setMessage('Template inspected. Review the column mappings before starting extraction.')
  }

  async function persistSpec() {
    if (!spec || !specId) throw new Error('Interpret guidelines before saving the schema.')
    let payload=spec
    if(schemaDraft!==null){
      try { payload=JSON.parse(schemaDraft) }
      catch { throw new Error('The JSON is incomplete. Correct it or discard the edits.') }
    }
    const headers:Record<string,string>={'Content-Type':'application/json'}
    if(revision) headers['If-Match']=revision
    const data=await request<Interpretation>('/guidelines/'+encodeURIComponent(specId), {method:'PUT',headers,body:JSON.stringify(payload)})
    acceptInterpretation(data)
    await refreshLibrary()
  }

  async function checksum(file: File) {
    const hash = sha256.create()
    const chunkSize = 4 * 1024 * 1024
    for (let offset = 0; offset < file.size; offset += chunkSize) {
      hash.update(new Uint8Array(await file.slice(offset, Math.min(file.size, offset + chunkSize)).arrayBuffer()))
    }
    return Array.from(hash.digest()).map(value => value.toString(16).padStart(2,'0')).join('')
  }

  async function startBatch(resume = false) {
    if (startReason) throw new Error(startReason)
    if (!settings?.api_key_configured) throw new Error('Configure and enable a provider in the backend environment before processing.')
    if (!externalConsent) throw new Error('Confirm permitted public or synthetic data before cloud processing.')
    if (!projectMode && (!specId || !spec)) throw new Error('Interpret the client guideline before starting extraction.')
    if (!files.length) throw new Error('Add images, TIFF files, or PDFs to the batch first.')
    if (overCount || overSize || tooLargeInputs || (!projectMode && (tooLargeTemplate || tooLargeGuide))) throw new Error('This selection exceeds one of the displayed file, image, template or aggregate limits.')

    let currentId = batchId
    if (projectMode && project && !resume) {
      const created=await request<{batch_id:string}>('/projects/'+project.project_id+'/start',{
        method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
          version:project.version,models,mode,automatic:autoRoute,fallback:autoRetry,series,document_type:typeHint,budget,external_authorized:externalConsent,free_usage_confirmed:free,
        }),
      })
      currentId=created.batch_id;setBatchId(currentId);setUploadBatchId(currentId)
    } else if (!resume || !currentId) {
      const form = new FormData()
      form.append('spec_id',specId)
      form.append('guideline_revision',revision)
      form.append('reviewed_warnings',String(reviewed))
      form.append('external_processing_authorized','true')
      if(template){
        form.append('template',template)
        form.append('template_sha256',templateHash)
        form.append('mappings',JSON.stringify(spec!.fields.map((field,i)=>({field:field.name,column:bindings[i]||null}))))
      }
      const created = await request<{batch_id:string}>('/batches/init', { method:'POST', body:form })
      currentId = created.batch_id; setBatchId(currentId); setUploadBatchId(currentId)
    } else {
      await request(`/batches/${currentId}/resume`, { method:'POST' })
    }
    const uploaded = await request<{checksums:string[]}>(`/batches/${currentId}/uploaded-checksums`)
    const known = new Set(uploaded.checksums)
    let skipped=0,queued=0,cursor=0,finished=0
    const uploadWorker=async()=>{for(;;){const index=cursor++;if(index>=files.length)return;const file=files[index]
      const hash=await checksum(file);if(known.has(hash)&&(!projectMode||resume)){skipped++;finished++;continue}
      setUploading({index:finished+1,total:files.length,name:prettyName(file)})
      const form=new FormData();form.append('file',file,prettyName(file));form.append('sha256',hash)
      const result=await request<{status:string}>(`/batches/${currentId}/uploads`,{method:'POST',body:form})
      if(result.status==='duplicate_skipped')skipped++;else queued++;known.add(hash);finished++
    }}
    try {
      const results=await Promise.allSettled(Array.from({length:!projectMode&&spec?.adjacent_record_key?1:Math.min(settings.concurrent_uploads||3,files.length)},uploadWorker))
      const failed=results.find(item=>item.status==='rejected')
      if(failed?.status==='rejected')throw new Error(failed.reason.message+' Uploaded files were saved. Use Resume upload to continue.')
    } finally { setUploading(null) }
    setMessage(`${queued} new files queued${skipped ? ` · ${skipped} already uploaded` : ''}.`)
    if(projectMode){setFiles([]);setExternalConsent(false);setFree(false)}
    if(currentId===batchId)await refreshBatch()
  }

  async function downloadWorkbook(kind: 'complete'|'partial') {
    if (!batchId) return
    const response = await fetch(`${API}/batches/${batchId}/workbook?include_issues=false&partial=${kind==='partial'}`)
    if (!response.ok) throw new Error((await response.json().catch(()=>({}))).detail || 'The workbook could not be created yet.')
    const url = URL.createObjectURL(await response.blob())
    const anchor = document.createElement('a'); anchor.href=url
    anchor.download=`historical-document-${kind==='partial'?'partial-':''}results-unverified.xlsx`; anchor.click()
    URL.revokeObjectURL(url)
  }

  async function downloadIssues() {
    if (!batchId) return
    const response = await fetch(`${API}/batches/${batchId}/issues.csv`)
    if (!response.ok) throw new Error('Issue report is not available.')
    const url=URL.createObjectURL(await response.blob());const anchor=document.createElement('a')
    anchor.href=url;anchor.download='historical-document-issues.csv';anchor.click();URL.revokeObjectURL(url)
  }

  async function batchAction(action: 'pause'|'cancel'|'retry'|'resume') {
    if (!batchId) return
    await request('/batches/'+encodeURIComponent(batchId)+'/'+action+(action==='resume'&&batch?.status==='paused'&&batch.project&&budget>batch.project.budget&&free?'?free_usage_confirmed=true&budget='+budget:''),{method:'POST'})
    await refreshBatch()
    setMessage({pause:'Batch paused. In-flight work will finish.',cancel:'Queued processing has been cancelled.',retry:'Unsuccessful documents have been queued for retry.',resume:'Cancelled pages have been queued again.'}[action])
  }

  async function loadHistory() {
    const data=await request<{batches:HistoryEntry[]}>('/batches');setHistory(data.batches);setPage('history')
  }

  async function openSettings() {
    await refreshSettings()
    const current=await request<Settings>('/settings');setSettings(current);setSettingsDraft(current);setConnectionMessage('');setSettingsOpen(true)
  }

  async function saveSettings() {
    if(!settingsDraft) return
    setSettingsBusy(true);setConnectionMessage('')
    try {
      const data=await request<Settings>('/settings',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({
        primary_model:settingsDraft.primary_model,fallback_model:settingsDraft.fallback_model,primary_provider:settingsDraft.primary_provider,
        max_concurrency:settingsDraft.max_concurrency,requests_per_minute:settingsDraft.requests_per_minute,
        processing_mode:'automatic',enable_fallback_model:settingsDraft.enable_fallback_model,
      })})
      if(data.primary_model!==settings?.primary_model||data.fallback_model!==settings?.fallback_model||data.enable_fallback_model!==settings?.enable_fallback_model)setExternalConsent(false)
      setSettings(data);setSettingsDraft(data);setConnectionMessage('Settings saved to the local backend.')
    } catch(reason) { setConnectionMessage(reason instanceof Error?reason.message:'Settings could not be saved.') }
    finally { setSettingsBusy(false) }
  }

  async function testConnection() {
    if(settings?.verified_models&&!window.confirm('Send a live test request to the selected account? Continue only if free usage is available.'))return
    setSettingsBusy(true);setConnectionMessage('Testing the selected provider...')
    const selected=settingsDraft?.primary_model
    const endpoint=selected&&selected!=='auto'?'/provider/test?model='+encodeURIComponent(selected):'/provider/test'
    try { const result=await request<{model:string;usage?:{total_tokens?:number}}>(endpoint,{method:'POST'});setConnectionMessage(`Connected to ${result.model}. ${result.usage?.total_tokens ? `${result.usage.total_tokens} tokens used.` : ''}`);await refreshSettings() }
    catch(reason) { setConnectionMessage(reason instanceof Error?reason.message:'Connection test failed.');await refreshSettings() }
    finally { setSettingsBusy(false) }
  }

  async function resumeProvider() {
    await request('/provider/resume',{method:'POST'});await refreshSettings();setMessage('Processing queue resumed.')
  }

  const setDraft = (key: keyof Settings, value: string|number|boolean) => setSettingsDraft(current => current ? ({...current,[key]:value}) : current)
  function chooseProvider(value:string) {
    const name=value as Settings['primary_provider']
    setDraft('primary_provider',name)
    if(name==='auto') { setDraft('primary_model','auto'); return }
    const entry=settings?.providers?.find(item=>item.provider===name)
    const model=entry?.models?.find(item=>name!=='groq'||item.capability==='vision')?.id
      || (name==='gemini'?'gemini-3.5-flash-lite':name==='groq'?'qwen/qwen3.8-27b':'qwen/qwen4-35b-a3b')
    setDraft('primary_model',`${name}:${model}`)
  }
  function fieldRow(field:Field,index:number){
    return <div className="field-row" key={field.name}>
      <span className="field-name" title={field.description}>{field.name}</span>
      <span className="field-type">{field.type}</span>
      <span className="required-mark">{field.required?'Required':'Optional'}</span>
      {templateInfo&&<select disabled={schemaDraft!==null||loading} aria-label={'Output column for '+field.name}
        value={bindings[index]||''} onChange={e=>{
          const column=e.target.value||null
          setBindings(current=>current.map((old,i)=>i===index?column:old))
          setOmitOptional(false)
          setUploadBatchId('')
        }}>
        <option value="">Unmapped</option>
        {previewHeaders.map((item,i)=><option key={i} value={item.value}>{item.label}</option>)}
      </select>}
    </div>
  }

  const visibleDocs = batch?.documents || []
  const pageIssues = visibleDocs.filter(doc=>doc.error)
  const hasIssues = !!batch && (batch.counts.failed + batch.counts.unresolved + batch.counts.cancelled > 0 || records.some(row=>row._unresolved_reason))

  return <div className="app-frame">
    <header className="topbar">
      <button className="brand" onClick={()=>setPage('dashboard')} aria-label="Historical Document AI Lite home"><span className="brand-mark"><BookOpenText size={20}/></span><span><b>Archive</b><small>DOCUMENT AI LITE</small></span></button>
      <nav className="top-nav" aria-label="Main navigation">
        <button className={page==='dashboard'?'nav-active':''} onClick={()=>setPage('dashboard')}><Activity size={16}/> Dashboard</button>
        <button className={page==='history'?'nav-active':''} onClick={()=>void runTask(loadHistory)}><History size={16}/> Batch history</button>
      </nav>
      <div className="top-actions">
        <div className={`connection-chip ${connected&&settings?.api_key_configured?'connected':'disconnected'}`}><span className="connection-dot"/>{!connected?'API offline':settings?.api_key_configured?'Provider configured':'Provider not configured'}</div>
        <button className="icon-button" onClick={()=>void openSettings()} aria-label="Open settings"><SettingsIcon size={18}/></button>
        <div className="avatar">AI</div>
      </div>
    </header>

    <main className="page-wrap">
      {page==='dashboard' ? <>
        <section className="hero-row"><div><div className="kicker"><Sparkles size={14}/> HISTORICAL DOCUMENT EXTRACTION</div><h1>From archive to <span>organized records.</span></h1><p>Interpret client instructions, process historical documents in batches and export a structured workbook.</p></div><div className="hero-note"><ShieldCheck size={18}/><span>Originals stay local<br/><b>AI processing uses the cloud</b></span></div></section>

        {!connected&&<div className="notice notice-error"><CloudOff size={18}/><div><b>Backend unavailable</b><span>Start the local API service to interpret guidelines or access saved batches.</span></div></div>}
        {settings?.provider_paused&&<div className="notice notice-warn"><AlertCircle size={19}/><div><b>Provider queue paused</b><span>Completed results are saved. Check the failed page for details, then resume when the service is available.</span></div><button className="button button-outline" onClick={()=>void runTask(resumeProvider)}>Resume queue</button></div>}

        <div className="dashboard-grid">
          <div className="workflow-stack">
            {projectMode&&<Projects model={models[0]} locked={loading} onChange={p=>{setProject(p);setExternalConsent(false);setFree(false);setSeries('');setTypeHint('');setUploadBatchId('')}}/>}
            {!!settings?.verified_models&&<button className="text-button" disabled={loading} onClick={()=>{setLegacy(!legacy);setExternalConsent(false);setFree(false)}}>{legacy?'Back to projects':'Advanced guideline tools'}</button>}
            {!projectMode&&<section className="panel workflow-panel">
              <div className="panel-heading"><div className="step-badge">01</div><div><h2>Client instructions</h2><p>Reuse saved rules or interpret a new guideline once.</p></div><span className="optional-tag">STEP 1</span></div>
              <div className="saved-picker">
                <label className="setting-label">Saved guidelines
                  <select value={specId} disabled={loading||guidelineRunning||guidelineJob?.status==='awaiting_selection'||schemaDraft!==null||rulesDirty}
                    onChange={e=>{const id=e.target.value;void runTask(()=>loadGuideline(id))}}>
                    <option value="">Upload a new guideline</option>
                    {specId&&!selectedGuide&&<option value={specId}>Current interpretation</option>}
                    {library.map(item=><option key={item.spec_id} value={item.spec_id}>
                      {[item.source_name,item.project,item.field_count+' fields',item.created_at+' UTC',item.review_required?'Review needed':''].filter(Boolean).join(' · ')}
                    </option>)}
                  </select>
                </label>
                <button className="button button-outline" aria-label="Refresh saved guidelines" disabled={loading} onClick={()=>void refreshLibrary()}><RefreshCw size={15}/></button>
              </div>
              {libraryError&&<div className="validation-note">{libraryError}</div>}
              {spec&&revision&&<DeleteSavedItem key={specId} kind="guideline"
                name={[selectedGuide?.source_name||'Saved guideline',selectedGuide?.project,selectedGuide?.created_at].filter(Boolean).join(' · ')}
                disabled={loading||guidelineRunning||schemaDraft!==null||rulesDirty}
                onDelete={()=>void runTask(deleteGuideline)}/>}
              {spec?<div className="file-row">
                <div className="file-type-icon"><BookOpenText size={20}/></div>
                <div className="file-copy"><b>{selectedGuide?.source_name||'Saved guideline'}</b>
                  <span>{[spec.selected_project_specification,spec.fields.length+' fields', 'Saved on this device'].filter(Boolean).join(' · ')}</span>
                </div>
                <button className="button button-quiet" disabled={loading||schemaDraft!==null||rulesDirty} onClick={()=>selectGuideline(null)}>New guideline</button>
              </div>:<div className="file-row">
                <div className="file-type-icon"><FileText size={20}/></div>
                <div className="file-copy"><b>{guide ? guide.name : 'Extraction guideline'}</b><span>{guide ? `${formatBytes(guide.size)} · ${guidelineJob?'Selected':'Ready to interpret'}` : guidelinePaused?'Saved on this device':`PDF, DOCX, TXT, JSON or XLSX · up to ${settings?.max_guideline_mb||500} MB`}</span></div>
                <label className="button button-quiet" htmlFor="guideline-file">{guide?'Replace':'Choose file'}</label>
                <input disabled={loading||guidelineRunning||guidelineJob?.status==='awaiting_selection'} id="guideline-file" className="sr-only" type="file" accept=".pdf,.docx,.txt,.md,.json,.xlsx" onChange={e=>{if(e.target.files?.[0])selectGuideline(e.target.files[0]);e.target.value=''}}/>
                {guide&&<button disabled={loading||guidelineRunning||guidelineJob?.status==='awaiting_selection'} className="icon-button subtle" onClick={()=>selectGuideline(null)} aria-label="Remove guideline"><X size={16}/></button>}
              </div>}
              {tooLargeGuide&&<div className="validation-note"><AlertCircle size={15}/>Guideline exceeds {settings?.max_guideline_mb} MB.</div>}
              {guidelineJob&&<div className="guideline-progress" aria-live="polite">
                <div className="progress-caption"><b>{{queued:'Queued',processing:'Running',paused:'Paused',ready:'Completed',ready_with_warnings:'Completed with warnings',failed:'Failed',cancelled:'Cancelled',awaiting_selection:'Awaiting selection'}[guidelineJob.status] || 'Uploading'} · {guidelineJob.status==='failed'?guidelineJob.error:guidelineJob.detail}</b><span>{guidelineJob.percent}%</span></div>
                <div className="progress-track" role="progressbar" aria-label="Guideline processing progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={guidelineJob.percent}><span style={{width:`${guidelineJob.percent}%`}}/></div>
                {guidelineRunning&&runningSeconds>=5&&<div className="micro-copy">{formatDuration(runningSeconds)} on this step · Progress updates when the current operation finishes.</div>}
                {(guidelineRunning||guidelineJob.status==='awaiting_selection')&&<button className="text-button" onClick={()=>void cancelGuideline().catch(reason=>setError(reason.message))}>Cancel guideline processing</button>}
                {guidelineJob.failed_stage&&<div className="micro-copy" style={{flexWrap:'wrap'}}>
                  {[guidelineJob.failed_stage, guidelineJob.model, guidelineJob.section, guidelineJob.http_status&&'HTTP '+guidelineJob.http_status,
                    guidelineJob.attempts&&'Attempts '+guidelineJob.attempts, guidelineJob.completed_sections!=null&&'Sections saved '+guidelineJob.completed_sections].filter(Boolean).join(' · ')}
                </div>}
                {guidelinePaused&&<div className="validation-note" role="alert"><AlertCircle size={15}/>{guidelineJob.error} {guidelineJob.quota_exhausted?'Resume when quota is available.':'Resume to retry. Changing models starts a separate interpretation.'}</div>}
              </div>}
              {guidelineJob?.status==='awaiting_selection'&&<div className="inline-actions"><label className="setting-label">Applicable project specification<select aria-label="Applicable project specification" value={projectChoice} onChange={e=>setProjectChoice(e.target.value)}><option value="">Choose a specification</option>{guidelineJob.project_ids?.map(id=><option key={id} value={id}>{id}</option>)}</select></label><button className="button button-primary" disabled={!projectChoice||loading||!externalConsent} onClick={()=>void runTask(chooseGuidelineProject)}>Use selected specification</button></div>}
              {!spec&&<div className="inline-actions">
                {guidelinePaused
                  ? <button className="button button-outline" disabled={loading} onClick={()=>void runTask(resumeGuideline)}><RefreshCw size={15}/> Resume from saved sections</button>
                  : <button className="button button-outline" onClick={()=>void runTask(interpretGuidelines)} disabled={schemaDraft!==null||!externalConsent||loading||guidelineRunning||guidelineJob?.status==='awaiting_selection'||!guide||tooLargeGuide}><Sparkles size={15}/>{guidelineRunning?'Interpreting…':'Interpret guidelines'}</button>}
                <span className="micro-copy"><LockKeyhole size={13}/> {!guide&&!guidelineJob?'Select a guideline to begin.':!externalConsent?'Confirm cloud authorization below.':'Completed sections are saved locally'}</span>
              </div>}
              <label className="fallback-toggle consent-toggle"><input type="checkbox" checked={externalConsent} onChange={e=>setExternalConsent(e.target.checked)}/><span><b>Authorize cloud processing for this batch and confirm sufficient free usage</b><small>I confirm this contains no confidential or sensitive personal data, and is public or synthetic. I checked the enabled provider's data terms.</small></span></label>
              {spec&&<div className="schema-preview">
                {spec.inspection_warnings?.map((warning,index)=><p key={index} className="validation-note">{warning}</p>)}
                {!!(spec.ambiguities as string[] | undefined)?.length&&<div className="validation-note"><AlertCircle size={15}/><span>Conflicting guideline instructions: {(spec.ambiguities as string[]).join(' ')}</span></div>}
                {guidelineCoverage&&<details className="more-fields"><summary>Guideline coverage: {guidelineCoverage.complete?'complete':'review required'}</summary><div className="detail-grid"><div><span>Worksheets read</span><b>{guidelineCoverage.worksheets_interpreted??0}/{guidelineCoverage.worksheets_discovered??0}</b></div><div><span>Unique images analyzed</span><b>{guidelineCoverage.images_analyzed??0}/{guidelineCoverage.unique_images_discovered??0}</b></div><div><span>Visual placements</span><b>{guidelineCoverage.image_placements??0}</b></div><div><span>Repeated placements reused</span><b>{guidelineCoverage.images_reused??0}</b></div></div>{guidelineCoverage.images_excluded?.map((item,index)=><p key={`${item.media}-${index}`}>Excluded {item.media}: {item.reason}</p>)}{guidelineCoverage.unresolved_visuals?.map((item,index)=><p key={`visual-${index}`}>Unresolved visual: {item}</p>)}{guidelineCoverage.unresolved_project_sections?.map((item,index)=><p key={`project-${index}`}>Project ambiguity: {item}</p>)}</details>}
                <div className="schema-title"><div><BadgeCheck size={16}/><b>{spec.fields.length} fields detected</b><span> · inline schema preview</span></div><details><summary>Rules</summary><p>{spec.rules?.join(' · ') || spec.language_policy}</p></details></div>
                <div className="field-list">{spec.fields.slice(0,7).map(fieldRow)}</div>
                {spec.fields.length>7&&<details className="more-fields"><summary>Show {spec.fields.length-7} more fields</summary>
                  {spec.fields.slice(7).map((field,index)=>fieldRow(field,index+7))}
                </details>}
                {reviewRequired&&<label className="fallback-toggle"><input type="checkbox" checked={reviewed} onChange={e=>setReviewed(e.target.checked)}/>
                  <span><b>I reviewed the coverage warnings and confirmed the applicable rules.</b><small>Correct any conflicting instructions before extraction.</small></span></label>}
                {templateInfo&&<div className="mapping-summary">
                  <b>{mappedColumns.length} of {spec.fields.length} fields mapped</b>
                  {missingOptional.length>0&&<label className="fallback-toggle"><input type="checkbox" checked={omitOptional} onChange={e=>setOmitOptional(e.target.checked)}/>
                    <span><b>Omit {missingOptional.length} unmapped optional fields from this Excel file</b><small>{missingOptional.map(f=>f.name).join(', ')}</small></span></label>}
                  {mappingProblem&&<div className="validation-note">{mappingProblem}</div>}
                </div>}
                <details className="advanced-schema">
                  <summary>Advanced schema</summary>
                  <label className="setting-label">Join consecutive pages by a unique record identifier
                    <select disabled={schemaDraft!==null} value={spec.adjacent_record_key||''} onChange={e=>{setRulesDirty(true);setSpec({...spec,adjacent_record_key:e.target.value||null})}}>
                      <option value="">Keep records separate</option>
                      {spec.fields.map(field=><option key={field.name} value={field.name}>{field.name}</option>)}
                    </select>
                  </label>
                  <label className="fallback-toggle"><input type="checkbox" disabled={schemaDraft!==null} checked={!!spec.allow_empty_records} onChange={e=>{setRulesDirty(true);setSpec({...spec,allow_empty_records:e.target.checked})}}/>
                    Treat an empty records list as a non-keyable page</label>
                  <p>Enable these options only when required by the guideline. Add exact local replacements under dictionaries, grouped by field name.</p>
                  <textarea aria-label="Extraction specification JSON" value={schemaDraft??JSON.stringify(spec,null,2)} onChange={e=>setSchemaDraft(e.target.value)}/>
                  {schemaDraft!==null&&<button className="text-button" onClick={()=>setSchemaDraft(null)}>Discard edits</button>}
                </details>
                {(rulesDirty||schemaDraft!==null)&&<div className="inline-actions">
                  <button disabled={loading} className="text-button" onClick={()=>void runTask(async()=>{await persistSpec();setMessage('Guideline corrections saved for future batches. Recheck template mappings.')})}><Check size={14}/> Save schema corrections</button>
                  {rulesDirty&&<button className="text-button" disabled={loading} onClick={()=>void runTask(()=>loadGuideline(specId))}>Revert to saved rules</button>}
                </div>}
              </div>}
            </section>}

            <section className="panel workflow-panel">
              {projectMode?<div className="panel-heading"><div className="step-badge">02</div><div><h2>Document images</h2><p>Results follow natural filename and page order.</p></div></div>:<>
              <div className="panel-heading"><div className="step-badge">02</div><div><h2>Workbook and documents</h2><p>Add a client template and select scans to process.</p></div><span className="optional-tag">STEP 2</span></div>
              {spec&&batchId&&uploadBatchId===batchId&&batch&&batch.batch_id===batchId&&['complete','partial','cancelled'].includes(batch.status)&&<button type="button" className="text-button next-batch" disabled={loading} onClick={prepareNextBatch}>New batch with this guideline</button>}
              <div className="template-row">
                <div className="template-icon"><FileSpreadsheet size={19}/></div><div className="file-copy"><b>{template?.name||'Excel template'}</b><span>{templateInfo?`${templateInfo.sheets.length} worksheet(s) inspected`:template?'Ready to inspect':`Optional · XLSX up to ${settings?.max_template_mb||100} MB`}</span></div>
                <label className="button button-quiet" htmlFor="template-file">{template?'Replace':'Add template'}</label><input id="template-file" disabled={loading} className="sr-only" type="file" accept=".xlsx" onChange={e=>{const f=e.target.files?.[0]||null;setTemplate(f);resetMappings();e.target.value='';if(f&&settings&&f.size>settings.max_template_mb*1024*1024)setError(`Excel template exceeds ${settings.max_template_mb} MB.`)}}/>
              {template&&<button aria-label="Remove template" disabled={loading} className="icon-button subtle" onClick={()=>{setTemplate(null);resetMappings()}}><X size={16}/></button>}
              {tooLargeTemplate&&<div className="validation-note">Template exceeds {settings?.max_template_mb} MB.</div>}{template&&<button className="button button-outline small" onClick={()=>void runTask(inspectTemplate)} disabled={loading||!specId||tooLargeTemplate||schemaDraft!==null||rulesDirty}>Suggest mappings</button>}
              </div>
              </>}
              <div className={`drop-zone ${dragging?'drop-zone-active':''}`} onDragOver={event=>{event.preventDefault();setDragging(true)}} onDragLeave={()=>setDragging(false)} onDrop={onDrop}>
                <div className="upload-icon"><Upload size={21}/></div><div><b>Drop document scans here</b><span>JPG/PNG/WEBP/TIFF up to {settings?.max_image_mb||100} MB; PDF up to {settings?.max_pdf_mb||250} MB · {settings?.max_batch_files||2000} files / {settings?.max_batch_mb||20480} MB total</span></div>
                <div className="drop-buttons"><button className="button button-outline" onClick={()=>fileInput.current?.click()}><FileImage size={15}/> Browse files</button><button className="button button-quiet" onClick={()=>folderInput.current?.click()}><FolderOpen size={16}/> Choose folder</button></div>
                <input ref={fileInput} className="sr-only" type="file" accept={IMAGE_ACCEPT} multiple onChange={onFileChange}/>
                <input ref={folderInput} className="sr-only" type="file" accept={IMAGE_ACCEPT} multiple onChange={onFileChange}/>
              </div>
              {files.length>0&&<div className="selection-summary"><div className="selection-main"><div className="selection-icon"><ImageIcon size={17}/></div><div><b>{files.length} file{files.length===1?'':'s'} selected</b><span>{formatBytes(totalBytes)} total · originals remain local</span></div></div><button className="text-button muted" onClick={()=>setFiles([])}>Clear selection</button></div>}
              {files.length>0&&<div className="file-preview-list">{files.slice(0,3).map((file,index)=><div key={`${prettyName(file)}-${file.lastModified}-${index}`}><span>{prettyName(file)}</span><small>{formatBytes(file.size)}</small></div>)}{files.length>3&&<div className="file-more">+ {files.length-3} more files in this selection</div>}</div>}
              {(overCount||overSize||tooLargeInputs)&&<div className="validation-note"><AlertCircle size={15}/>{tooLargeInputs?`An image exceeds ${settings?.max_image_mb} MB or a PDF exceeds ${settings?.max_pdf_mb} MB.`:overCount?`Limit is ${settings?.max_batch_files} files.`:`Batch size exceeds ${settings?.max_batch_mb} MB.`}</div>}
              {projectMode&&<fieldset className="projects options" disabled={loading}>
                {!!project?.guide.conditional_fields.length&&<label>Batch series<input value={series} onChange={e=>setSeries(e.target.value)} placeholder="Enter the full batch identifier"/><small>Conditional fields apply to {project.guide.prefixes.join(', ')}</small></label>}
                {!!project&&!!Object.keys(project.guide.classification).length&&<label>Expected document type<select value={typeHint} onChange={e=>setTypeHint(e.target.value)}>
                  <option value="">Classify each image</option>
                  {Object.keys(project.guide.classification).map(t=><option key={t}>{t}</option>)}
                </select></label>}
                <label>Maximum requests, including retries<input type="number" min={1} max={10000} value={budget||''} onChange={e=>{setBudget(Number(e.target.value));setFree(false)}}/></label>
                <ModelPool verified={verified} selected={models} max={maximum} candidates={allCandidates}
                  batch={batch?.project?batch.batch_id:undefined} pool={batch?.project?JSON.parse(batch.project.models):undefined}
                  eta={batch?.eta_seconds} mode={mode} setMode={setMode}
                  automatic={autoRoute} setAutomatic={setAutomatic} fallback={autoRetry} setFallback={setFallback}
                  select={next=>{setApprovedModels(next);setFree(false);setExternalConsent(false)}}
                  onChecked={async()=>{setFree(false);setExternalConsent(false);setApprovedModels(null);await refreshSettings()}}/>
                <label className="confirm"><input type="checkbox" checked={externalConsent} onChange={e=>{setApprovedModels(models);setExternalConsent(e.target.checked)}}/> I authorize sending these scans, relevant instructions and masked format examples to {Array.from(new Set(models.map(m=>m.split(':')[0]))).join(', ')||'the selected providers'}.</label>
                <label className="confirm"><input type="checkbox" checked={free} onChange={e=>setFree(e.target.checked)}/> I confirmed free usage for this request limit on all selected accounts.</label>
              </fieldset>}
              {!projectMode&&<div className="mode-strip"><div className="mode-mark"><Sparkles size={16}/></div><div><b>Automatic AI processing</b><span>Multimodal extraction · original-language values</span></div><span className="mode-selected"><Check size={13}/> Selected</span></div>}
              {uploading&&<div className="uploading-line"><LoaderCircle size={15} className="spin"/><span>Uploading {uploading.index} of {uploading.total}</span><b>{uploading.name}</b></div>}
              <div className="start-row"><button className="button button-primary start-button" onClick={()=>void runTask(()=>startBatch(false))} aria-describedby="start-reason" disabled={loading||!!startReason}><Sparkles size={17}/>{loading?'Preparing extraction...':'Start extraction'}</button>{canResumeUpload&&!!files.length&&<button className="button button-outline" onClick={()=>void runTask(()=>startBatch(true))} disabled={loading||!!startReason}><RefreshCw size={15}/> Resume upload</button>}<span className="micro-copy"><ShieldCheck size={13}/> AI results are unverified</span></div>
              <div id="start-reason" className="micro-copy" aria-live="polite">{startReason}</div>
            </section>
          </div>

          <aside className="side-stack">
            <section className="panel status-panel"><div className="side-heading"><div><p className="eyebrow">PROVIDER</p><h2>{projectMode?'Vision pool':settings?.primary_provider === 'auto' ? 'Automatic' : settings?.primary_provider || 'Provider' }</h2></div><div className={`provider-indicator ${connected&&settings?.api_key_configured?'on':''}`}>{connected&&settings?.api_key_configured?<Wifi size={16}/>:<CloudOff size={16}/>}</div></div><div className="provider-model">{projectMode?(models.length?models.length+' selected for next batch':'Vision check required'):settings?.primary_model||'Select a provider'}</div><p className="side-note">{projectMode?'Based on saved image tests':'Image understanding and structured extraction'}</p>{Object.entries(settings?.cooldowns||{}).map(([provider,secs])=><p className="side-note" key={provider}>{provider} {secs>31536000?'disabled. Check access.':`cooling down for ${secs}s`}</p>)}<button className="side-link" onClick={()=>void openSettings()}>Connection and settings <ArrowRight size={14}/></button></section>
            <section className="panel progress-panel"><div className="side-heading"><div><p className="eyebrow">CURRENT BATCH</p><h2>{batch?batch.status:'Ready to begin'}</h2></div>{batch&&<span className={`status-pill ${statusTone(batch.status)}`}>{batch.status}</span>}</div>
              {batch?<><div className="progress-track" role="progressbar" aria-label="Batch progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={progress}><span style={{width:`${progress}%`}}/></div><div className="progress-caption"><b>{doneCount} of {batch.total} pages</b><span>{progress}%</span></div><div className="metric-grid"><Metric label="Queued" value={batch.counts.queued}/><Metric label="Processing" value={batch.counts.processing}/><Metric label="Completed" value={batch.counts.complete}/><Metric label="Failed" value={batch.counts.failed}/><Metric label="Unresolved" value={batch.counts.unresolved}/><Metric label="Cancelled" value={batch.counts.cancelled||0}/><Metric label="Excluded by guideline" value={batch.counts.excluded||0}/></div><div className="time-stats"><div><Clock3 size={15}/><span>Elapsed</span><b>{formatDuration(batch.elapsed_seconds)}</b></div><div><Activity size={15}/><span>Throughput</span><b>{batch.throughput_per_minute?`${batch.throughput_per_minute}/min`:'Calculating'}</b></div><div><ArrowRight size={15}/><span>Est. remaining</span><b>{formatDuration(batch.eta_seconds)}</b></div></div>{batch.project&&<div className="project-files"><span>{batch.project.series||'Project batch'} {'\u00b7'} v{batch.project.version}</span><span>{(JSON.parse(batch.project.models) as string[]).join(' / ')}</span><span>{batch.project.used} of {batch.project.budget} requests used {'\u00b7'} {batch.project.duplicates} duplicate files</span></div>}<div className="batch-controls">
              {batch.waiting&&<><p role="status">Paused for capacity. {batch.waiting.reason} {batch.waiting.until?'Automatic retry after '+new Date(batch.waiting.until*1000).toLocaleString():'Check the provider settings and verify access.'}</p><button type="button" className="text-button" onClick={()=>void runTask(resumeProvider)}>Recheck availability</button></>}
              {['processing','waiting'].includes(batch.status)&&<button className="button button-outline full-width" onClick={()=>void runTask(()=>batchAction('pause'))}>Pause batch</button>}
              {batch.status==='paused'&&<button className="button button-outline full-width" disabled={!!batch.project&&batch.project.used>=batch.project.budget&&(budget<=batch.project.budget||!free)} onClick={()=>void runTask(()=>batchAction('resume'))}>{batch.project&&budget>batch.project.budget&&free?'Resume with '+budget+' requests':'Resume batch'}</button>}
              {batch.status==='paused'&&batch.project&&batch.project.used>=batch.project.budget&&<p>Raise the request cap and confirm available free usage to resume.</p>}{['queued','processing','waiting'].includes(batch.status)&&<button className="button button-outline full-width" onClick={()=>void runTask(()=>batchAction('cancel'))}>Cancel queued work</button>}{batch.status==='cancelled'&&<button className="button button-outline full-width" onClick={()=>void runTask(()=>batchAction('resume'))}>Resume cancelled pages</button>}{!['cancelled','paused','waiting'].includes(batch.status)&&(batch.counts.failed+batch.counts.unresolved)>0&&<button className="button button-quiet full-width" onClick={()=>void runTask(()=>batchAction('retry'))}><RefreshCw size={14}/> Retry unsuccessful files</button>}</div></>:<div className="empty-progress"><div className="empty-ring"><Activity size={21}/></div><p>Progress will appear here<br/>when a batch starts.</p><span>No statistics are shown until there is real processing data.</span></div>}
            </section>
            <section className="privacy-card"><LockKeyhole size={16}/><div><b>Local-first workflow</b><span>Files are stored locally. Cloud requests use selected rules, masked examples and document images.</span></div></section>
          </aside>
        </div>

        {batch&&<section className="panel results-panel"><div className="results-heading"><div><div className="eyebrow">EXTRACTION OUTPUT</div><h2>Records <span>{records.length}</span></h2><p>Extracted values are generated by AI and have not been verified.</p></div><div className="result-actions"><button className="button button-outline" onClick={()=>void runTask(()=>downloadWorkbook('partial'))} disabled={!records.length}><Download size={15}/> Partial Excel</button><button className="button button-primary" onClick={()=>void runTask(()=>downloadWorkbook('complete'))} disabled={!records.length||!!uploading||batch.status!=='complete'} title={batch.status!=='complete'?'Download partial Excel until all pages are complete.':undefined}><ArrowDownToLine size={15}/> Completed Excel</button><button className="button button-quiet" onClick={()=>void runTask(downloadIssues)} disabled={!hasIssues}><FileText size={15}/> Issues CSV</button></div></div>
          <div className="results-toolbar"><div className="search-box"><Search size={16}/><input aria-label="Search extracted records" placeholder="Search records, names, dates…" value={query} onChange={e=>setQuery(e.target.value)}/>{query&&<button onClick={()=>setQuery('')} aria-label="Clear search"><X size={14}/></button>}</div><span>Showing {shownRecords.length} of {matchedRecords.length} matches</span></div>
          {pageIssues.length>0&&<details className="more-fields" open>
            <summary>Pages needing attention ({pageIssues.length})</summary>
            {pageIssues.slice(0,10).map(doc=><p key={doc.id}><b>{doc.source_name}{doc.page?' · Page '+doc.page:''}</b> — {doc.error}</p>)}
            {pageIssues.length>10&&<p>Download Issues CSV for all affected pages.</p>}
          </details>}
          {records.length===0?<div className="table-empty">{batch.counts.queued+batch.counts.processing>0&&!settings?.provider_paused&&<LoaderCircle size={20} className="spin"/>}<span>{batch.status==='complete'?'No keyable records on the processed pages.':settings?.provider_paused?'Provider queue paused. Saved work is available.':batch.status==='partial'||batch.status==='cancelled'?'No records saved. Check the batch issues.':'No records saved yet. Completed documents will appear here.'}</span></div>:matchedRecords.length===0?<div className="table-empty"><Search size={19}/><span>No records match “{query}”.</span></div>:<div className="records-wrap"><table className="records-table"><thead><tr><th>Source</th><th>Page</th>{dynamicFields.slice(0,8).map(field=><th key={field}>{field}</th>)}<th>Status</th><th>Inspect</th></tr></thead><tbody>{shownRecords.map((row,index)=>{const doc=visibleDocs.find(item=>item.source_name===recordSource(row)&&item.page===(row._page??null));const unresolved=doc?.status==='unresolved'||Boolean(row._unresolved_reason);return <tr key={`${recordSource(row)}-${String(row._page)}-${index}`}><td className="source-cell"><span className="source-icon"><FileImage size={14}/></span>{recordSource(row)||'Document'}</td><td>{row._page==null?'—':String(row._page)}</td>{dynamicFields.slice(0,8).map(field=><td key={field} title={recordValue(row[field])}>{recordValue(row[field])}</td>)}<td><span className={`status-pill ${unresolved?'warn':'good'}`}>{unresolved?'Unresolved':'Unverified'}</span></td><td><div className="inspect-actions">{doc&&<button className="icon-button compact" aria-label={`View source image for ${recordSource(row)}`} onClick={()=>setImageDocument(doc)}><Eye size={15}/></button>}<button className="text-button inspect-button" onClick={()=>setSelectedRecord(row)}>Details</button></div></td></tr>})}</tbody></table>{matchedRecords.length>100&&<div className="table-footer">Showing first 100 matches. Refine the search to narrow results.</div>}</div>}
        </section>}

      </> : <HistoryView entries={history} loading={loading} onRefresh={()=>void runTask(loadHistory)} onOpen={id=>{setBatchId(id);setPage('dashboard')}}/>}

      {(error||message)&&<div className={`toast ${error?'toast-error':'toast-success'}`} role={error?'alert':'status'}>{error?<AlertCircle size={16}/>:<Check size={16}/>}<span>{error||message}</span><button onClick={()=>{setError('');setMessage('')}} aria-label="Dismiss notification"><X size={15}/></button></div>}
    </main>

    {settingsOpen&&settingsDraft&&<div className="modal-backdrop" role="presentation" onMouseDown={event=>{if(event.target===event.currentTarget)setSettingsOpen(false)}}><section className="modal settings-modal" role="dialog" aria-modal="true" aria-labelledby="settings-title"><div className="modal-head"><div><p className="eyebrow">LOCAL CONFIGURATION</p><h2 id="settings-title">Provider settings</h2></div><button className="icon-button" onClick={()=>setSettingsOpen(false)} aria-label="Close settings"><X size={18}/></button></div><div className="connection-status"><span className={`connection-dot ${settings?.api_key_configured?'':'offline'}`}/><div><b>{settings?.api_key_configured?'API key configured':'API key not configured'}</b><span>{settings?.api_key_configured?'The key stays in the backend environment and is never sent to this page.':'No enabled provider has a configured key. Add NVIDIA_API_KEY to the project .env, then restart the backend. Gemini and Groq also need their provider enable flags set.'}</span></div><button className="button button-outline small" onClick={()=>void testConnection()} disabled={settingsBusy||!settings?.api_key_configured}>{settingsBusy?'Testing…':'Test connection'}</button></div><label className="setting-label">Primary provider<select value={settingsDraft.primary_provider} onChange={e=>chooseProvider(e.target.value)}><option value="auto">Automatic selection</option><option value="nvidia" disabled={!settings?.providers?.find(p=>p.provider==="nvidia")?.enabled||!settings?.providers?.find(p=>p.provider==="nvidia")?.credential_configured}>NVIDIA</option><option value="gemini" disabled={!settings?.providers?.find(p=>p.provider==="gemini")?.enabled||!settings?.providers?.find(p=>p.provider==="gemini")?.credential_configured}>Google Gemini</option><option value="groq" disabled={!settings?.providers?.find(p=>p.provider==="groq")?.enabled||!settings?.providers?.find(p=>p.provider==="groq")?.credential_configured}>Groq</option></select></label><label className="setting-label">Primary model (provider:model for an explicit model)<input value={settingsDraft.primary_model} onChange={e=>setDraft('primary_model',e.target.value)}/></label><label className="setting-label">Fallback model<input value={settingsDraft.fallback_model} onChange={e=>setDraft('fallback_model',e.target.value)}/></label><div className="setting-grid"><label className="setting-label">Request concurrency<input type="number" min="1" max="64" value={settingsDraft.max_concurrency} onChange={e=>setDraft('max_concurrency',Number(e.target.value))}/></label><label className="setting-label">Requests per minute<input type="number" min="1" max="300" value={settingsDraft.requests_per_minute} onChange={e=>setDraft('requests_per_minute',Number(e.target.value))}/></label></div><label className="setting-label">Processing mode<select value="automatic" disabled><option value="automatic">Automatic AI extraction</option></select></label><label className="fallback-toggle"><input type="checkbox" checked={settingsDraft.enable_fallback_model} onChange={e=>setDraft('enable_fallback_model',e.target.checked)}/><span><b>Allow automatic fallback model</b><small>Use only with accounts confirmed for free usage.</small></span></label><div className="usage-box"><div className="usage-head"><Activity size={16}/><b>Configured provider candidates</b></div>{(settings?.providers||[]).filter(p=>p.provider!=='nvidia-parse').map(p=><div key={p.provider}><span>{p.provider} · {p.enabled&&p.credential_configured?'Configured':p.enabled?'Credential required':'Disabled'}</span><b>{p.models?.map(m=>`${m.id}: ${m.check_status}`).join(' · ')||'No models configured'}</b></div>)}<div className="usage-head"><Activity size={16}/><b>Usage from provider responses</b></div><div><span>Requests with usage</span><b>{settings?.usage.requests_with_usage??0}</b></div><div><span>Input tokens</span><b>{settings?.usage.prompt_tokens??0}</b></div><div><span>Output tokens</span><b>{settings?.usage.completion_tokens??0}</b></div></div>{!!candidates.length&&<details className="projects"><summary>Verify a vision model with a synthetic scan</summary>
      <select aria-label="Vision test model" value={testModel} onChange={e=>{setTestModel(e.target.value);setTestConsent(false)}}><option value="">Choose a model</option>{candidates.map(c=><option key={c}>{c}</option>)}</select>
      <label className="confirm"><input type="checkbox" checked={testConsent} onChange={e=>setTestConsent(e.target.checked)}/> I confirmed free usage and authorize one synthetic image request.</label>
      <button className="button button-outline" disabled={!testConsent||!testModel||settingsBusy} onClick={async()=>{
        setSettingsBusy(true)
        try{
          const check=await request<{valid:boolean}>('/provider/verify-vision',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({model:testModel,free_synthetic_request_authorized:testConsent})})
          setConnectionMessage(check.valid?'Vision check passed.':'Returned values differed from the synthetic labels.')
          setApprovedModels(null);setFree(false);setExternalConsent(false)
          await refreshSettings()
        }catch(e){setConnectionMessage((e as Error).message)}
        finally{setTestConsent(false);setSettingsBusy(false)}
      }}>Run vision check</button>
    </details>}{connectionMessage&&<p className="connection-message" role="status">{connectionMessage}</p>}<div className="modal-actions"><button className="button button-quiet" onClick={()=>setSettingsOpen(false)}>Close</button><button className="button button-primary" onClick={()=>void saveSettings()} disabled={settingsBusy}>Save settings</button></div></section></div>}

    {selectedRecord&&<div className="modal-backdrop" role="presentation" onMouseDown={event=>{if(event.target===event.currentTarget)setSelectedRecord(null)}}><section className="modal detail-modal" role="dialog" aria-modal="true" aria-labelledby="record-title"><div className="modal-head"><div><p className="eyebrow">SOURCE EVIDENCE</p><h2 id="record-title">{recordSource(selectedRecord)||'Extracted record'}</h2></div><button className="icon-button" onClick={()=>setSelectedRecord(null)} aria-label="Close record details"><X size={18}/></button></div><div className="detail-grid">{Object.entries(selectedRecord).filter(([key])=>!key.startsWith('_')).map(([key,value])=><div key={key}><span>{key}</span><b>{recordValue(value)}</b></div>)}</div>{Array.isArray(selectedRecord._evidence)&&<div className="evidence-box"><b>Evidence excerpts</b>{(selectedRecord._evidence as string[]).length?(selectedRecord._evidence as string[]).map((item,index)=><blockquote key={index}>{item}</blockquote>):<span>No excerpt returned for this record.</span>}</div>}<div className="unverified-note"><ShieldCheck size={16}/> AI-generated · Unverified · {String(selectedRecord._provider || "")} {String(selectedRecord._model || "")}</div></section></div>}

    {imageDocument&&batchId&&<div className="modal-backdrop image-backdrop" role="presentation" onMouseDown={event=>{if(event.target===event.currentTarget)setImageDocument(null)}}><section className="modal image-modal" role="dialog" aria-modal="true" aria-labelledby="image-title"><div className="modal-head"><div><p className="eyebrow">ORIGINAL SOURCE</p><h2 id="image-title">{imageDocument.source_name}{imageDocument.page?` · page ${imageDocument.page}`:''}</h2></div><button className="icon-button" onClick={()=>setImageDocument(null)} aria-label="Close image preview"><X size={18}/></button></div><img src={`${API}/batches/${batchId}/documents/${imageDocument.id}/image`} alt={`Source document ${imageDocument.source_name}`}/></section></div>}
  </div>
}

function Metric({label,value}:{label:string;value:number}) { return <div className="metric"><span>{label}</span><b>{value}</b></div> }

function HistoryView({entries,loading,onRefresh,onOpen}:{entries:HistoryEntry[];loading:boolean;onRefresh:()=>void;onOpen:(id:string)=>void}) {
  return <section className="panel history-panel"><div className="history-heading"><div><p className="eyebrow">LOCAL BATCH RECORDS</p><h1>Batch history</h1><p>Recent extraction batches saved in this workspace.</p></div><button className="button button-outline" onClick={onRefresh} disabled={loading}><RefreshCw size={15}/> Refresh</button></div>{!entries.length?<div className="history-empty"><History size={24}/><b>No batches yet</b><span>New extraction runs will appear here.</span></div>:<div className="history-table-wrap"><table className="history-table"><thead><tr><th>Created</th><th>Batch</th><th>Status</th><th>Pages</th><th>Completed</th><th>Failed</th><th></th></tr></thead><tbody>{entries.map(entry=><tr key={entry.id}><td>{new Date(`${entry.created_at.replace(' ','T')}Z`).toLocaleString()}</td><td><code>{entry.id.slice(0,8)}</code></td><td><span className={`status-pill ${statusTone(entry.status)}`}>{entry.status}</span></td><td>{entry.total}</td><td>{entry.complete+entry.unresolved}</td><td>{entry.failed}</td><td><button className="button button-quiet small" onClick={()=>onOpen(entry.id)}>Open batch <ArrowRight size={14}/></button></td></tr>)}</tbody></table></div>}</section>
}
