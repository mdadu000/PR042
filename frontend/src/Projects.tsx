import {memo, useCallback, useEffect, useMemo, useState} from 'react'
import {BookOpenText, Check, FileSpreadsheet, LoaderCircle, LockKeyhole} from 'lucide-react'
import {DeleteSavedItem} from './DeleteSavedItem'

type Entry={project_id:string;version:number;name:string;status:'select'|'review'|'approved';revision?:string;built_in?:boolean}
type Column={key:string;address:string;header:string;format:string;types:string[];markers:string[];zero_padded:boolean}
export type Profile=Entry & {
  selected:string;choices:string[];guideline:{name:string};guidelines?:{name:string}[];reference:{name:string}
  template:{columns:Column[];sheets:{name:string;example_count:number}[]}
  guide:{placements:{row:number;sheet:string;guideline_name?:string}[];warnings:string[];definitions:Record<string,{description?:string}>;conditional_fields:string[]
    classification:Record<string,{description:string}>;checkpoints:{applied:boolean}[];prefixes:string[];rules:string[]}
  mappings:Record<string,string>;adjacent_record_key?:string;continuation_type?:string;duplicate_policy?:string;instructions?:string
  series_id?:string;client_exception_confirmed?:boolean;do_not_key_exception?:boolean;built_in?:boolean
  p14?:{project?:string;series?:string;restricted_headers?:string[];restricted_batch_prefixes?:string[];scope_counts?:Record<string,number>;canonical_count?:number}|null
}
const idOf=(p:Entry)=>p.project_id+'/'+p.version
const bestBuiltIn=(rows:Entry[])=>rows.filter(item=>item.built_in&&item.status==='approved')
  .sort((a,b)=>b.version-a.version)[0]

type ColumnRowProps={column:Column;restricted:boolean;value:string;types:string[];definitions:Record<string,{description?:string}>;definitionKeys:string[];onPick:(key:string,value:string)=>void}
const ColumnRow=memo(function ColumnRow({column:c,restricted,value,types,definitions,definitionKeys,onPick}:ColumnRowProps){
  return <div className={restricted?'column-restricted':''}>
    <label>{c.address} · {c.header}{restricted&&<> <LockKeyhole size={14} aria-label="Batch-restricted" /></>}
      <select aria-label={'Map '+c.key} value={value} onChange={e=>onPick(c.key,e.target.value)}>
        <option value="">Choose mapping</option>
        {!!types.length&&<option value="@class">Document classification</option>}
        <option value="@literal">Extract using the header and approved rules</option>
        <option value="@filename">Image filename</option><option value="@page">Page number</option><option value="@blank">Leave blank</option>
        {definitionKeys.map(k=><option key={k}>{k}</option>)}
      </select>
    </label>
    {types.length>0&&!value&&c.header.toLowerCase()==='doctype'&&<small>Choose Document classification if this column holds the image type. Check the separate abbreviation field before approval.</small>}
    {restricted&&<small>Batch-restricted: keyed only for the approved batch prefixes; otherwise blank unless the client exception is confirmed.</small>}
    <small>{c.format} {c.zero_padded?'· Keep leading zeros':''} {definitions[value]?.description}</small>
  </div>
})
async function api<T>(url='',init?:RequestInit):Promise<T>{
  const res=await fetch('/api/projects'+url,init)
  const data=await res.json()
  if(!res.ok) throw new Error(typeof data.detail==='string'?data.detail:'Check project files and configuration.')
  return data
}
export function Projects({onChange,locked}:{onChange:(p:Profile|null)=>void;locked:boolean}){
  const [list,setList]=useState<Entry[]>([])
  const [profile,setProfile]=useState<Profile|null>(null)
  const [editing,setEditing]=useState(false)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [notice,setNotice]=useState('')
  const [review,setReview]=useState(false)
  const [all,setAll]=useState(false)
  const [visual,setVisual]=useState('')
  const [bindings,setBindings]=useState<Record<string,string>>({})
  const [continuation,setContinuation]=useState('')
  const [adjacent,setAdjacent]=useState('')
  const [duplicate,setDuplicate]=useState('skip')
  const [notes,setNotes]=useState('')
  const [seriesId,setSeriesId]=useState('')
  const [exception,setException]=useState(false)
  function show(p:Profile|null){
    setNotice('')
    setVisual('')
    setProfile(p);setReview(false);setEditing(false)
    setBindings(p?.mappings||{});setAll(false);setNotes(p?.instructions||'')
    setContinuation(p?.continuation_type||'');setAdjacent(p?.adjacent_record_key||'');setDuplicate(p?.duplicate_policy||'skip')
    setSeriesId(p?.series_id||'');setException(!!p?.client_exception_confirmed)
    onChange(p?.status==='approved'?p:null)
  }
  async function run(action:()=>Promise<Profile|null>){
    setBusy(true);setError('')
    try{
      const p=await action()
      show(p)
      setList(await api<Entry[]>())
    }catch(e){setError((e as Error).message)}
    finally{setBusy(false)}
  }
  useEffect(()=>{
    let active=true
    setBusy(true)
    void api<Entry[]>().then(async rows=>{
      if(!active)return
      setList(rows)
      const entry=bestBuiltIn(rows)
      if(entry){
        const p=await api<Profile>('/'+idOf(entry))
        if(active)show(p)
      }
    }).catch(()=>{if(active)setError('Could not open projects. Check the local server.')}).finally(()=>{if(active)setBusy(false)})
    return ()=>{active=false}
  },[])
  const p=profile
  const columns=p?.template?.columns||[]
  const remaining=columns.filter(c=>!bindings[c.key])
  const types=useMemo(()=>Object.keys(p?.guide?.classification||{}),[p?.guide?.classification])
  const definitions=p?.guide?.definitions||{}
  const definitionKeys=useMemo(()=>Object.keys(definitions),[definitions])
  const pickMapping=useCallback((key:string,value:string)=>{setBindings(prev=>({...prev,[key]:value}));setReview(false)},[])
  const unresolved=columns.filter(c=>!p?.mappings[c.key])
  const versions=list.filter(item=>item.project_id===p?.project_id)
  const latest=!p||versions[0]?.version===p.version
  const p14=p?.p14||null
  const restrictedHeaders=p14?.restricted_headers||[]
  const restrictedPrefixes=p14?.restricted_batch_prefixes||[]
  const cleanSeries=seriesId.trim()
  const seriesOnAllowList=!!cleanSeries&&restrictedPrefixes.some(prefix=>{
    const upper=cleanSeries.toUpperCase(), wanted=prefix.toUpperCase()
    return upper.startsWith(wanted)&&!/^[0-9]/.test(upper.slice(wanted.length))
  })
  const p14Eligible=!!p14&&(seriesOnAllowList||exception)
  const approveBlocked=!review||!!remaining.length||!latest||(!!p14&&!cleanSeries)
  const scope=p14?.scope_counts||{}
  async function remove(all:boolean){
    if(!p)return
    const whole=all||versions.length===1
    const revision=versions[0]?.revision
    setBusy(true);setNotice('');setError('')
    try{
      await api('/'+(whole?p.project_id:idOf(p)),{method:'DELETE',headers:revision?{'If-Match':revision}:{}})
      show(null)
      setList(items=>items.filter(item=>whole?item.project_id!==p.project_id:idOf(item)!==idOf(p)))
      setNotice(whole?'Project deleted.':'Version '+p.version+' deleted. Other versions are still available.')
      setList(await api<Entry[]>())
    }catch(e){setError((e as Error).message)}
    finally{setBusy(false)}
  }
  return <section className="panel workflow-panel projects">
    <div className="panel-heading"><div className="step-badge">01</div><div><h2>Project</h2><p>{p?.built_in&&p.status==='approved'?'Built-in P14_042 format ready · no guideline upload needed':'Built-in P14_042 format loads automatically'}</p></div></div>
    <fieldset disabled={busy||locked}>
      {p&&<div className="project-chooser"><span className="status-pill good">{p.name} · v{p.version} · Approved</span></div>}
      {notice&&<p role="status">{notice}</p>}
      {p?.built_in&&p.status==='approved'&&!editing&&<div className="built-in-card" role="status">
        <Check size={17}/><div><b>Built-in format ready — no upload needed</b>
          <span>{p.name} · {columns.length} columns matching excelformat.xlsx · French dates, names, Header Language and P14_042 rules apply automatically to similar image sets.</span></div>
      </div>}
      {p&&<div className="project-files">
        {(p.guidelines?.length?p.guidelines:[p.guideline]).map((guide,index)=><a key={guide.name+index}
          href={p.guidelines?.length?'/api/projects/'+idOf(p)+'/original/guidelines/'+index:'/api/projects/'+idOf(p)+'/original/guideline'}>
          <BookOpenText size={15}/>{guide.name}</a>)}
        <a href={'/api/projects/'+idOf(p)+'/original/reference'}><FileSpreadsheet size={15}/>{p.reference.name}</a>
        {columns.length>0&&<span>{columns.length} columns · {p.template.sheets.reduce((n,s)=>n+s.example_count,0)} example rows · {p.guide.checkpoints.filter(c=>c.applied).length} saved sections used</span>}
        {!editing&&!p.built_in&&versions.length>0&&<DeleteSavedItem key={idOf(p)} kind="project" name={p.name}
          version={p.version} count={versions.length} onDelete={all=>void remove(all)}/>}
      </div>}
      {p&&latest&&<div className="inline-actions">
        {p.status==='approved'&&<button className="text-button" onClick={()=>{if(editing)show(p);else{setEditing(true);onChange(null)}}}>{editing?'Discard edits':p.built_in?'Customize format':'Edit configuration'}</button>}
      </div>}
      {p&&(p.status==='review'||editing)&&<div className="mapping-review">
        <b>{p.selected||p.name} · {remaining.length} {remaining.length===1?'mapping':'mappings'} to resolve</b>
        <details open={!!p.guide.warnings.length}><summary>Guideline checks ({p.guide.warnings.length})</summary>
          <ul>{p.guide.warnings.map(w=><li key={w}>{w}</li>)}</ul>
        </details>
        <details><summary>Classification and general rules</summary>
          {types.map(t=><p key={t}><b>{t}</b> {p.guide.classification[t].description}</p>)}
          {p.guide.rules.map(r=><p key={r}>{r}</p>)}
        </details>
        {!!p.guide.placements?.length&&<details><summary>View embedded examples ({p.guide.placements.length})</summary>
          <select aria-label="Embedded example" value={visual} onChange={e=>setVisual(e.target.value)}>
            <option value="">Select an example to display locally</option>
            {p.guide.placements.map((v,i)=><option key={i} value={String(i)}>{i+1}. {v.guideline_name?v.guideline_name+' · ':''}{v.sheet} · row {v.row||'unknown'}</option>)}
          </select>
          {visual&&<a target="_blank" rel="noreferrer" href={'/api/projects/'+idOf(p)+'/visuals/'+visual}><img loading="lazy" style={{maxHeight:420,objectFit:'contain'}} src={'/api/projects/'+idOf(p)+'/visuals/'+visual} alt="Embedded guideline example"/></a>}
        </details>}
        {p14&&<div className="p14-notes">
          <details open><summary>Project notes</summary>
            <p><b>Batch-restricted fields:</b> Mother Maiden Name and Doctype/Notes are keyed only when the batch/series ID starts with one of {restrictedPrefixes.join(', ')}. For every other batch these two columns stay blank (batch_restricted) unless the client confirms an exception. Header Language is always keyed for data records (fr for French, de/du/la otherwise; never nl).</p>
            <p><b>Baptism and Burial:</b> Baptism is keyed as Event Type Birth, and Burial as Event Type Death. The subtype stays in review metadata only and never becomes a workbook column.</p>
          </details>
          <label>Batch / series ID (required)
            <input aria-label="Batch / series ID" value={seriesId} onChange={e=>{setSeriesId(e.target.value);setReview(false)}} placeholder="e.g. 63448.IDX.016" />
            <small>{cleanSeries?(p14Eligible?'Allowed: Mother Maiden Name and Doctype/Notes may be keyed; Header Language is always keyed.':'Not on the allow-list: Mother Maiden Name and Doctype/Notes stay blank (batch_restricted); Header Language is always keyed.'):'Enter the batch/series ID to check the restricted-field allow-list.'}</small>
          </label>
          <label className="confirm"><input type="checkbox" checked={exception} onChange={e=>{setException(e.target.checked);setReview(false)}} /> Client confirmed an exception for batch-restricted fields.</label>
          <p><b>Scope / eligibility summary:</b> {columns.length} workbook columns in order. Per record: B={scope.B??40} birth, M={scope.M??81} marriage, D={scope.D??53} death, XM={scope.XM??76} mixed marriage, XN={scope.XN??76} mixed banns, O=notes only. Fields outside the record's scope stay blank.</p>
        </div>}
        {!p14&&<button className="text-button" onClick={()=>setAll(!all)}>{all?'Show originally unresolved':'Review all '+columns.length+' columns'}</button>}
        {p14&&<p><b>{columns.length} columns in workbook order</b> · {restrictedHeaders.length} batch-restricted fields are marked with a lock.</p>}
        <div className="project-columns">{(all||p14?columns:unresolved).map(c=><ColumnRow key={c.key} column={c}
          restricted={restrictedHeaders.includes(c.header)} value={bindings[c.key]||''} types={types}
          definitions={definitions} definitionKeys={definitionKeys} onPick={pickMapping}/>)}</div>
        <details open={!!types.length}><summary>Continuation, duplicate and extraction rules</summary>
          {!!types.length&&<label>Continuation page type<select value={continuation} onChange={e=>setContinuation(e.target.value)}>
            <option value="">No automatic page joins by type</option>{types.map(t=><option key={t}>{t}</option>)}
          </select></label>}
          <label>Shared record key<select value={adjacent} onChange={e=>setAdjacent(e.target.value)}>
            <option value="">No shared key</option>{columns.map(c=><option key={c.key}>{c.key}</option>)}
          </select></label>
          <label>Identical scans<select value={duplicate} onChange={e=>setDuplicate(e.target.value)}>
            <option value="skip">Keep the first scan in filename order</option>
            {types.includes('Duplicate')&&<option value="classify">Mark later copies as Duplicate</option>}
          </select></label>
          <label>Additional approved instructions<textarea value={notes} onChange={e=>setNotes(e.target.value)}/></label>
        </details>
        <label className="confirm"><input type="checkbox" checked={review} onChange={e=>setReview(e.target.checked)}/> I reviewed the specification, warnings, rules and mappings.</label>
        <button disabled={approveBlocked} className="button button-primary" onClick={()=>void run(()=>api('/'+p.project_id+'/approve',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
          version:p.version,reviewed:review,mappings:bindings,continuation_type:continuation,adjacent_record_key:adjacent||null,duplicate_policy:duplicate,instructions:notes,
          series_id:seriesId.trim(),client_exception_confirmed:exception,
        })}))}><Check size={15}/>{editing?'Save as new version':'Approve project'}</button>
      </div>}
    </fieldset>
    {busy&&<p className="inline-actions" role="status"><LoaderCircle className="spin" size={16}/> Reading local project files…</p>}
    {error&&<p className="validation-note" role="alert">{error}</p>}
  </section>
}
