import { useEffect, useState } from 'react'
import { formatDuration } from './utils'

type Model = {
  model:string, capability:string, state:string, active:number, check:string, reason:string, seconds:number|null,
  tokens?:number, requests?:number, successes?:number, failures?:number, latency_ms?:number, rpm?:number,
  unreported?:number, unresolved?:number, field_accuracy?:number|null
}
type Snapshot = {
  models:Model[], quotas:Record<string,Record<string,[number,number]>>, workers:number, in_flight:number,
  limit:number, target:number, completed_minute:number, waiting_retry:number,
  machine:{cpu:number,ram:number,free_gb:number,net_errors:number,network_kbps:number,pressure:boolean}
}
type PoolProps = {
  verified:string[], selected:string[], max:number, automatic:boolean, fallback:boolean, candidates:string[],
  select:(models:string[])=>void, setAutomatic:(value:boolean)=>void, setFallback:(value:boolean)=>void,
  onChecked:()=>Promise<void>, mode:string, setMode:(mode:string)=>void, batch?:string, pool?:string[], eta?:number|null
}

export function ModelPool(props:PoolProps) {
  const {verified,selected,select,max,automatic,fallback,candidates,batch} = props
  const [busy,setBusy] = useState(false)
  const [checks,setChecks] = useState<string[]>([])
  const [data,setData] = useState<Snapshot>()
  const [error,setError] = useState(false)
  const [poolOpen,setPoolOpen] = useState(false)
  const [statsOpen,setStatsOpen] = useState(false)
  useEffect(()=>{
    if(!poolOpen&&!statsOpen)return
    const controller=new AbortController()
    let timer:number
    async function refresh(){
      try {
        const res=await fetch('/api/performance'+(batch?'?batch_id='+encodeURIComponent(batch):''),{signal:controller.signal})
        if(!res.ok)throw Error()
        const result=await res.json()
        if(!controller.signal.aborted){setData(result);setError(false)}
      }catch{if(!controller.signal.aborted)setError(true)}
      if(!controller.signal.aborted)timer=window.setTimeout(refresh,4000)
    }
    void refresh()
    return ()=>{controller.abort();window.clearTimeout(timer)}
  },[batch,poolOpen,statsOpen,busy])

  async function testAll(){
    if(!window.confirm(`Authorize up to ${candidates.length} synthetic checks on all configured accounts? Continue only if every request is free. No uploaded files are used.`))return
    setBusy(true)
    setChecks([])
    try{
      for(const model of candidates){
        let outcome='Connection failed'
        try{
          const res=await fetch('/api/provider/verify',{method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({model,free_synthetic_request_authorized:true})})
          const result=await res.json()
          outcome=res.ok?(result.valid?'Passed':'Did not match reference'):(result.detail||'Check failed')
        }catch{/* keep the remaining providers independent */}
        setChecks(old=>[...old,model+' · '+outcome])
      }
      await props.onChecked()
    }finally{setBusy(false)}
  }
  const rows=data?.models??[]
  const pool=props.pool??selected
  const sum=(key:'requests'|'tokens'|'rpm'|'unreported')=>rows.reduce((n,r)=>n+(r[key]??0),0)
  const count=(state:string)=>rows.filter(r=>r.capability==='vision'&&r.state===state).length
  const health=(m:Model)=>m.state+(m.seconds?' · '+formatDuration(m.seconds):'')+(m.reason?' · '+m.reason:'')
  return <>
    <label>Processing mode<select value={props.mode} onChange={e=>props.setMode(e.target.value)}>
      <option value="maximum">Maximum Free-Tier Performance</option>
      <option value="balanced">Balanced Mode</option>
      <option value="accuracy">Accuracy Priority Mode</option>
    </select></label>
    <details className="model-pool" onToggle={e=>setPoolOpen(e.currentTarget.open)}>
      <summary>Approved vision models <span>{selected.length} selected</span></summary>
      <div className="pool-actions">
        <button type="button" className="text-button" disabled={verified.length>max||!verified.length}
          onClick={()=>select([...verified])}>Select all verified vision models</button>
        <button type="button" className="text-button" onClick={()=>select([])}>Deselect all</button>
      </div>
      {verified.length>max&&<p>Choose up to {max} models under the configured limit.</p>}
      {!verified.length&&<p>No verified vision models. Run a synthetic check first.</p>}
      {verified.map(model=>{
        const row=rows.find(r=>r.model===model)
        return <label className="confirm" key={model}>
          <input type="checkbox" checked={selected.includes(model)} disabled={!selected.includes(model)&&selected.length>=max}
            onChange={e=>select(e.target.checked?[...selected,model]:selected.filter(m=>m!==model))}/>
          <span>{model}{row&&<small>{health(row)}</small>}</span>
        </label>
      })}
      <label className="confirm"><input type="checkbox" checked={automatic} onChange={e=>props.setAutomatic(e.target.checked)}/>
        Intelligent automatic model selection</label>
      <label className="confirm"><input type="checkbox" checked={fallback} onChange={e=>props.setFallback(e.target.checked)}/>
        Automatic fallback within the approved pool</label>
      <p>{automatic?'Routes by quality, availability and speed.':'Shares pages evenly among eligible models.'} One request per page unless a retry is needed.</p>
      {rows.filter(m=>!verified.includes(m.model)).map(m=><p key={m.model}>{m.model} · {m.capability} · {health(m)}<small>{m.check}</small></p>)}
      <button type="button" className="button button-outline small" disabled={busy||!candidates.length} onClick={()=>void testAll()}>
        {busy?`Testing ${checks.length} / ${candidates.length}…`:'Test all configured models'}
      </button>
      <div aria-live="polite">{checks.map(c=><p key={c}>{c}</p>)}</div>
    </details>
    <details className="model-pool" onToggle={e=>setStatsOpen(e.currentTarget.open)}>
      <summary>Performance and Model Management</summary>
      {error&&<p role="alert">Could not refresh performance counters.</p>}
      {data&&<>
        <p>{props.pool?'Current batch':'All project batches'} · {pool.length} enabled · {rows.filter(r=>r.active>0).length} active · {data.in_flight} in flight</p>
        <p>Vision catalogue · {count('available')} available · {count('cooldown')} in cooldown · {count('disabled')} disabled · {count('verification required')} need verification</p>
        <div className="performance-grid">
          {Object.entries({'Workers':data.workers,'Current limit':data.limit,'Completed / min':data.completed_minute,
            'Requests / min':sum('rpm'),'Requests':sum('requests'),'Reported tokens':sum('tokens'),
            'Awaiting retry':data.waiting_retry,'Est. remaining':formatDuration(props.eta??null)}).map(([key,value])=>
              <div key={key}><b>{value}</b><small>{key}</small></div>)}
        </div>
        {sum('unreported')>0&&<p>{sum('unreported')} requests without final token counts.</p>}
        <p>CPU {data.machine.cpu}% · RAM {data.machine.ram}% · {data.machine.free_gb} GB free · {data.machine.network_kbps} KiB/s · {data.machine.net_errors} network errors {data.machine.pressure?'· High resource use':''}</p>
        <b>Shared quotas · {Math.round(data.target*100)}% target</b>
        <p>Rolling minute and day. Usage includes reservations for requests without final token counts.</p>
        {Object.entries(data.quotas).map(([key,values])=><div className="quota-row" key={key}>
          <b>{key}</b>{Object.entries(values).map(([k,[used,limit]])=><small key={k}>{k.toUpperCase()} {used.toLocaleString()} / {limit.toLocaleString()} ({Math.round(used*100/limit)}%)</small>)}
        </div>)}
        {rows.map(m=><div className="quota-row" key={m.model}><b>{m.model}</b><small>{health(m)} · {m.active} active</small>
          <small>{m.requests||0} requests · {m.successes||0} successful · {m.failures||0} failed · {m.unresolved||0} unresolved · {m.latency_ms==null?'No timing':(m.latency_ms/1000).toFixed(2)+'s average'}</small>
          {m.field_accuracy!=null&&<small>Reference accuracy {(m.field_accuracy*100).toFixed(1)}%</small>}
        </div>)}
      </>}
    </details>
  </>
}
