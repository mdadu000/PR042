import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import App, { guidelineJobPath } from './App'

const emptySettings = {
  api_key_configured:false, primary_provider:'auto', primary_model:'nvidia:qwen/qwen4-35b-a3b', fallback_model:'nvidia/nemotron-3.5-super-vl-120b-a12b',
  max_concurrency:3, requests_per_minute:20, processing_mode:'automatic', enable_fallback_model:false,
  provider_paused:false, max_batch_files:1000, max_batch_mb:2048,
  usage:{requests_with_usage:0,prompt_tokens:0,completion_tokens:0,total_tokens:0},providers:[],
}

beforeEach(() => {
  vi.stubGlobal('localStorage',{getItem:vi.fn(()=>null),setItem:vi.fn(),removeItem:vi.fn(),clear:vi.fn()})
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(emptySettings), {status:200,headers:{'Content-Type':'application/json'}})))
})
afterEach(() => { cleanup();sessionStorage.clear();vi.unstubAllGlobals() })

describe('single dashboard shell', () => {
  it('shows the automatic workflow and a real empty progress state', async () => {
    render(<App />)
    expect(await screen.findByRole('heading',{name:/From archive to organized records/i})).toBeInTheDocument()
    expect(screen.getByText('Automatic AI processing')).toBeInTheDocument()
    expect(screen.getByText(/No statistics are shown until there is real processing data/i)).toBeInTheDocument()
    expect(screen.getByText('Provider not configured')).toBeInTheDocument()
  })

  it('opens compact settings without exposing a key value', async () => {
    render(<App />)
    fireEvent.click(await screen.findByRole('button',{name:'Open settings'}))
    expect(await screen.findByRole('dialog',{name:'Provider settings'})).toBeInTheDocument()
    expect(screen.getByText(/Add NVIDIA_API_KEY to the project \.env, then restart the backend/i)).toBeInTheDocument()
    expect(screen.getByRole('button',{name:'Test connection'})).toBeDisabled()
  })
})

describe('batch controls',()=>{
  it('uses a single API prefix for cancellation, retry and resume',async()=>{
    vi.mocked(localStorage.getItem).mockReturnValue('saved')
    const base='/api/batches/saved'
    let status='processing'
    const posts:string[]=[]
    vi.stubGlobal('fetch',vi.fn(async(input:RequestInfo|URL,init?:RequestInit)=>{
      if(init?.method==='POST'){
        posts.push(String(input))
        status=String(input).endsWith('/cancel')?'cancelled':'processing'
        return Response.json({})
      }
      if(input==='/api/settings')return Response.json(emptySettings)
      if(input===base+'/results')return Response.json({rows:[],verified:false})
      if(input===base)return Response.json({batch_id:'saved',status,total:2,elapsed_seconds:12,documents:[
        {id:'doc',source_name:'001.png',status:'failed',attempts:1,error:'Provider timed out.'}],
        counts:{failed:1,queued:status==='processing'?1:0,processing:0,unresolved:0,complete:0,cancelled:status==='cancelled'?1:0}})
      return Response.json({},{status:404})
    }))
    render(<App/>)
    fireEvent.click(await screen.findByRole('button',{name:'Cancel queued work'}))
    fireEvent.click(await screen.findByRole('button',{name:'Resume cancelled pages'}))
    await screen.findByRole('button',{name:'Cancel queued work'})
    fireEvent.click(screen.getByRole('button',{name:'Retry unsuccessful files'}))
    await waitFor(()=>expect(posts).toEqual([base+'/cancel',base+'/resume',base+'/retry']))
    expect(screen.getByRole('button',{name:'Completed Excel'})).toBeDisabled()
  })
})

describe('guideline project selection job identity',()=>{
  it('allows the same file to be retried after an interrupted upload',async()=>{
    class InterruptedUpload {
      upload={onprogress:(_event:Partial<ProgressEvent>)=>{}}
      onerror=()=>{}
      open(){}
      send(){
        this.upload.onprogress({lengthComputable:true,loaded:1,total:2})
        queueMicrotask(()=>this.onerror())
      }
    }
    vi.stubGlobal('XMLHttpRequest',InterruptedUpload)
    render(<App/>)
    fireEvent.change(document.getElementById('guideline-file')!,{target:{files:[new File(['rules'],'guide.txt')]}})
    fireEvent.click(screen.getByLabelText(/Authorize cloud processing for this batch/i))
    fireEvent.click(screen.getByRole('button',{name:'Interpret guidelines'}))
    expect(await screen.findByRole('alert')).toHaveTextContent('Guideline upload failed')
    expect(screen.getByRole('button',{name:'Interpret guidelines'})).toBeEnabled()
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
  })

  it('shows a paused model response inline and retries the saved job without another upload',async()=>{
    const path='/api/guidelines/jobs/paused-job'
    sessionStorage.setItem('historical-ai-guideline-job','paused-job')
    let retries=0
    vi.stubGlobal('fetch',vi.fn(async(input:RequestInfo|URL,init?:RequestInit)=>{
      if(input==='/api/settings')return Response.json(emptySettings)
      if(input===path+'/retry'&&init?.method==='POST'){
        retries++
        return Response.json({status:'queued'})
      }
      if(input===path)return Response.json(retries
        ? {status:'ready',stage:'ready',percent:100,detail:'Guideline interpreted.',spec_id:'saved',spec:{fields:[{name:'Record',type:'string',required:false}],rules:[]}}
        : {status:'paused',stage:'paused',percent:70,detail:'Interpretation paused.',error:'The model reached its output limit on text section 1.',quota_exhausted:false})
      return Response.json({}, {status:404})
    }))
    render(<App/>)
    expect(await screen.findByRole('alert')).toHaveTextContent('output limit on text section 1')
    expect(screen.queryByText(/quota exhausted/i)).not.toBeInTheDocument()
    const resume=screen.getByRole('button',{name:'Resume from saved sections'})
    fireEvent.click(resume)
    expect(await screen.findByText(/Confirm cloud processing before resuming/i)).toBeInTheDocument()
    expect(retries).toBe(0)
    fireEvent.click(screen.getByLabelText(/Authorize cloud processing for this batch/i))
    fireEvent.click(resume)
    expect(await screen.findByText('1 fields detected')).toBeInTheDocument()
    expect(retries).toBe(1)
    expect(sessionStorage.getItem('historical-ai-guideline-job')).toBeNull()
  })

  it('clears an expired job after a server restart',async()=>{
    sessionStorage.setItem('historical-ai-guideline-job','expired')
    vi.stubGlobal('fetch',vi.fn(async(input:RequestInfo|URL)=>input==='/api/settings'
      ? Response.json(emptySettings)
      : Response.json({detail:'Guideline processing job not found.'},{status:404})))
    render(<App/>)
    expect(await screen.findByRole('alert')).toHaveTextContent('Select the same file and project')
    expect(sessionStorage.getItem('historical-ai-guideline-job')).toBeNull()
    expect(screen.queryByText('Interpreting…')).not.toBeInTheDocument()
  })

  it('rejects missing identifiers before constructing an API request',()=>{
    for(const invalid of [undefined,null,'','   ','undefined',' undefined ','null','upload']){
      expect(()=>guidelineJobPath(invalid,'select-project')).toThrow(/identifier is missing or invalid/i)
    }
    expect(guidelineJobPath('job-abc123','select-project')).toBe('/guidelines/jobs/job-abc123/select-project')
  })

  it('keeps the creation job id while polling and resumes the same job after project selection',async()=>{
    const createdId='job-created-abc123'
    let selected=false
    let selectionRequest:{url:string;body:unknown}|null=null
    const fetchMock=vi.fn(async(input:RequestInfo|URL,init?:RequestInit)=>{
      const url=String(input)
      if(url==='/api/settings')return new Response(JSON.stringify({...emptySettings,api_key_configured:true}),{status:200,headers:{'Content-Type':'application/json'}})
      if(url===`/api/guidelines/jobs/${createdId}`){
        const response=selected
          ?{status:'ready',stage:'ready',percent:100,detail:'Guideline interpreted.',spec_id:'spec-ready',cached:false,spec:{fields:[{name:'Nom',type:'string',required:true}],rules:[],multiple_records_per_image:false,nested_and_repeating:false},json_schema:{}}
          :{status:'awaiting_selection',stage:'awaiting_selection',percent:50,detail:'Choose a specification.',project_ids:['DEMO_042','DEMO_036']}
        return new Response(JSON.stringify(response),{status:200,headers:{'Content-Type':'application/json'}})
      }
      if(url===`/api/guidelines/jobs/${createdId}/select-project`&&init?.method==='POST'){
        selectionRequest={url,body:JSON.parse(String(init.body))};selected=true
        return new Response(JSON.stringify({status:'processing',project_id:'DEMO_042'}),{status:200,headers:{'Content-Type':'application/json'}})
      }
      if(url==='/api/templates/inspect'&&init?.method==='POST')return new Response(JSON.stringify({template:{sheets:[{name:'Records',headers:['Name']} ]},suggested_mappings:[{field:'Nom',column:'Records!Name'}]}),{status:200,headers:{'Content-Type':'application/json'}})
      return new Response(JSON.stringify({detail:`Unexpected request ${url}`}),{status:404,headers:{'Content-Type':'application/json'}})
    })
    vi.stubGlobal('fetch',fetchMock)
    class UploadXHR {
      upload:{onprogress:((event:ProgressEvent)=>void)|null}={onprogress:null}
      status=200;responseText='';onload:(()=>void)|null=null;onerror:(()=>void)|null=null;onabort:(()=>void)|null=null
      open(){}
      send(){this.responseText=JSON.stringify({job_id:createdId,status:'queued'});queueMicrotask(()=>this.onload?.())}
      abort(){this.onabort?.()}
    }
    vi.stubGlobal('XMLHttpRequest',UploadXHR)
    render(<App />)
    const input=document.getElementById('guideline-file') as HTMLInputElement
    fireEvent.change(input,{target:{files:[new File(['rules'],'guide.txt',{type:'text/plain'})]}})
    fireEvent.click(await screen.findByLabelText(/Authorize cloud processing for this batch/i))
    fireEvent.click(screen.getByRole('button',{name:'Interpret guidelines'}))
    expect(await screen.findByRole('combobox',{name:'Applicable project specification'})).toBeInTheDocument()
    fireEvent.change(screen.getByRole('combobox',{name:'Applicable project specification'}),{target:{value:'DEMO_042'}})
    fireEvent.click(screen.getByRole('button',{name:'Use selected specification'}))
    await waitFor(()=>expect(screen.getByText('1 fields detected')).toBeInTheDocument())
    expect(selectionRequest).toEqual({url:`/api/guidelines/jobs/${createdId}/select-project`,body:{project_id:'DEMO_042'}})
    expect(fetchMock.mock.calls.some(([url])=>String(url)===`/api/guidelines/jobs/${createdId}`)).toBe(true)
    fireEvent.change(document.getElementById('template-file') as HTMLInputElement,{target:{files:[new File(['template'],'template.xlsx')]}})
    fireEvent.click(await screen.findByRole('button',{name:'Suggest mappings'}))
    expect(await screen.findByRole('combobox',{name:'Output column for Nom'})).toHaveValue('Records!Name')
    const scans=document.querySelector('input[type="file"][multiple]') as HTMLInputElement
    fireEvent.change(scans,{target:{files:[new File(['scan'],'scan.png',{type:'image/png'})]}})
    const start=screen.getByRole('button',{name:'Start extraction'})
    expect(start).toBeEnabled()
    const consent=screen.getByLabelText(/Authorize cloud processing for this batch/i)
    fireEvent.click(consent)
    expect(start).toBeDisabled()
    fireEvent.click(consent)
    const mapping=screen.getByRole('combobox',{name:'Output column for Nom'})
    fireEvent.change(mapping,{target:{value:''}})
    expect(start).toBeDisabled()
    fireEvent.change(mapping,{target:{value:'Records!Name'}})
    expect(start).toBeEnabled()
    fireEvent.click(screen.getByText('Advanced schema'))
    const json=screen.getByLabelText('Extraction specification JSON')
    fireEvent.change(json,{target:{value:'{'}})
    expect(json).toHaveValue('{')
    expect(start).toBeDisabled()
    fireEvent.click(screen.getByText('Discard edits'))
    expect(start).toBeEnabled()
    expect(sessionStorage.getItem('historical-ai-guideline-job')).toBeNull()
  })
})

describe('saved guidelines',()=>{
  it('loads completed rules locally, guards the required fields, and scopes mappings to a new batch',async()=>{
    const posts:string[]=[]
    const submitted:FormData[]=[]
    const guidelines=[
      {spec_id:'first',source_name:'Guide.xlsx',project:'DEMO_042',field_count:3,created_at:'2026-01-01 12:00:00'},
      {spec_id:'second',source_name:'Guide.xlsx',project:'DEMO_036',field_count:3,created_at:'2026-01-02 12:00:00'}
    ]
    vi.stubGlobal('fetch',vi.fn(async(input:RequestInfo|URL,init?:RequestInit)=>{
      const path=String(input)
      if(init?.method)posts.push(path)
      if(path==='/api/settings')return Response.json({...emptySettings,api_key_configured:true})
      if(path==='/api/guidelines')return Response.json({guidelines})
      const saved=guidelines.find(g=>path==='/api/guidelines/'+g.spec_id)
      if(saved)return Response.json({...saved,revision:'approved',review_required:saved.spec_id==='first',
        spec:{rules:['Transcribe both values.'],selected_project_specification:saved.project,
          fields:[{name:'DocType',required:true,type:'string'},{name:'Doctype',required:true,type:'string'},
            {name:'Note',required:false,type:'string'}]}})
      if(path==='/api/templates/inspect')return Response.json({template:{sheets:[{name:'Out',headers:['DocType','Doctype']}]},
        template_sha256:'workbook',suggested_mappings:[{field:'DocType',column:'Out!DocType'},{field:'Doctype',column:null},{field:'Note',column:null}]})
      if(path==='/api/batches/init'){
        submitted.push(init!.body as FormData)
        return Response.json({detail:'Controlled end of test'},{status:422})
      }
      return Response.json({},{status:404})
    }))
    render(<App/>)
    const selector=screen.getByRole('combobox',{name:'Saved guidelines'})
    await screen.findByRole('option',{name:/Guide.xlsx.*DEMO_042/})
    fireEvent.change(selector,{target:{value:'first'}})
    await screen.findByText('3 fields detected')
    expect(posts).toEqual([])
    expect(screen.queryByRole('button',{name:'Interpret guidelines'})).not.toBeInTheDocument()
    fireEvent.click(screen.getByLabelText(/Authorize cloud processing for this batch/i))
    fireEvent.change(document.getElementById('template-file')!,{target:{files:[new File(['template'],'output.xlsx')]}})
    fireEvent.click(screen.getByRole('button',{name:'Suggest mappings'}))
    const second=await screen.findByRole('combobox',{name:'Output column for Doctype'})
    fireEvent.change(document.querySelector('input[type="file"][multiple]')!,{target:{files:[new File(['x'],'001.png')]}})
    const start=screen.getByRole('button',{name:'Start extraction'})
    expect(start).toBeDisabled()
    fireEvent.click(screen.getByLabelText(/reviewed the coverage warnings/i))
    expect(start).toBeDisabled()
    fireEvent.change(second,{target:{value:'Out!DocType'}})
    expect(start).toBeDisabled()
    fireEvent.change(second,{target:{value:'Out!Doctype'}})
    expect(start).toBeDisabled()
    fireEvent.click(screen.getByLabelText(/Omit 1 unmapped optional/i))
    expect(start).toBeEnabled()
    fireEvent.click(start)
    await screen.findByText('Controlled end of test')
    expect(posts).toEqual(['/api/templates/inspect','/api/batches/init'])
    expect(submitted[0].get('guideline_revision')).toBe('approved')
    expect(submitted[0].get('template_sha256')).toBe('workbook')
    expect(JSON.parse(String(submitted[0].get('mappings')))).toEqual([
      {field:'DocType',column:'Out!DocType'},{field:'Doctype',column:'Out!Doctype'},{field:'Note',column:null}])
    fireEvent.change(selector,{target:{value:'second'}})
    await waitFor(()=>expect(selector).toHaveValue('second'))
    expect(screen.queryByRole('combobox',{name:'Output column for Doctype'})).not.toBeInTheDocument()
    expect(screen.getByLabelText(/Authorize cloud processing for this batch/i)).not.toBeChecked()
    expect(start).toBeDisabled()
  })
})
