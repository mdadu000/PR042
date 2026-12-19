import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import {afterEach,expect,it,vi} from 'vitest'
import {Projects} from './Projects'

afterEach(()=>{cleanup();vi.unstubAllGlobals()})

it('shows only the latest approved built-in format without guideline upload controls',async()=>{
  const entries=[
    {name:'P14_042',version:3,project_id:'p14',status:'approved',built_in:true},
    {name:'P14_042',version:2,project_id:'p14',status:'review'},
    {name:'P14_042',version:1,project_id:'p14',status:'approved'},
  ]
  const entry=entries[0]
  const columns=['ImageName','DocType'].map(key=>({key,header:key,address:'Sheet1!'+key,format:'',types:[],markers:[],zero_padded:false}))
  const profile={...entry,selected:'',choices:[],series_id:'63448',built_in:true,
    guide:{rules:[],warnings:[],placements:[],conditional_fields:[],definitions:{},classification:{},checkpoints:[],prefixes:[]},
    reference:{name:'excelformat.xlsx'},guideline:{name:'Guidelines.pdf'},guidelines:[{name:'Guidelines.pdf'},{name:'Keywords.pdf'}],
    template:{sheets:[{name:'Sheet1',example_count:0}],columns},mappings:{ImageName:'@filename',DocType:'@class'},
    p14:{project:'P14_042',series:'63448',restricted_headers:['Mother Maiden Name','Doctype'],restricted_batch_prefixes:['63448.IDX.016'],scope_counts:{},canonical_count:90}}
  const calls=vi.fn(async(input:RequestInfo|URL)=>{
    if(input==='/api/projects')return Response.json(entries)
    if(input==='/api/projects/p14/3')return Response.json(profile)
    throw Error(String(input))
  })
  vi.stubGlobal('fetch',calls)
  render(<Projects locked={false} onChange={vi.fn()}/>)
  expect(await screen.findByText('Built-in format ready — no upload needed')).toBeInTheDocument()
  expect(screen.getByText('P14_042 · v3 · Approved')).toBeInTheDocument()
  expect(screen.queryByText(/P14_042 · v1/)).not.toBeInTheDocument()
  expect(screen.queryByText(/P14_042 · v2/)).not.toBeInTheDocument()
  expect(screen.queryByLabelText('Saved project')).not.toBeInTheDocument()
  expect(screen.queryByText(/Create a project/)).not.toBeInTheDocument()
  expect(screen.queryByRole('button',{name:/New project/})).not.toBeInTheDocument()
  expect(screen.queryByLabelText(/Project name/)).not.toBeInTheDocument()
  expect(screen.queryByLabelText(/Guidelines · up to 3 documents/)).not.toBeInTheDocument()
  expect(calls.mock.calls.map(call=>String(call[0]))).toEqual(['/api/projects','/api/projects/p14/3'])
})

it('never offers project creation or guideline upload when no approved built-in exists',async()=>{
  const calls=vi.fn(async(_input:RequestInfo|URL)=>{
    await Promise.resolve()
    return Response.json([])
  })
  vi.stubGlobal('fetch',calls)
  render(<Projects locked={false} onChange={vi.fn()}/>)
  await waitFor(()=>expect(calls).toHaveBeenCalledTimes(1))
  expect(screen.queryByText(/Create a project/)).not.toBeInTheDocument()
  expect(screen.queryByRole('button',{name:/New project/})).not.toBeInTheDocument()
  expect(screen.queryByLabelText(/Project name/)).not.toBeInTheDocument()
  expect(screen.queryByLabelText(/Guidelines · up to 3 documents/)).not.toBeInTheDocument()
})

it('customizes the approved built-in format, saves mappings and posts a new version',async()=>{
  const entry={name:'Archive',version:1,project_id:'unit',status:'approved',built_in:true}
  const p={...entry,selected:'Archive',choices:[],built_in:true,guide:{rules:[],warnings:[],placements:[],conditional_fields:[],definitions:{Doctype:{description:'abbreviation'}},classification:{Birth:{description:'birth records'}},checkpoints:[]},
    reference:{name:'ref.xlsx'},guideline:{name:'instructions.xlsx'},template:{sheets:[{name:'S',example_count:0}],columns:['DocType','Doctype'].map(key=>({key,header:key,address:'S!'+key}))},
    mappings:{DocType:'',Doctype:'Doctype'}}
  const change=vi.fn()
  const calls=vi.fn(async(input:RequestInfo|URL,init?:RequestInit)=>{
    if(input==='/api/projects')return Response.json([entry])
    if(input==='/api/projects/unit/1')return Response.json(p)
    if(input==='/api/projects/unit/approve'){
      expect(JSON.parse(String(init?.body)).mappings).toEqual({DocType:'@class',Doctype:'Doctype'})
      return Response.json({...p,status:'approved'})
    }
    throw Error(String(input))
  })
  vi.stubGlobal('fetch',calls)
  render(<Projects locked={false} onChange={change}/>)
  fireEvent.click(await screen.findByRole('button',{name:'Customize format'}))
  expect(await screen.findByText(/1 mapping to resolve/)).toBeInTheDocument()
  fireEvent.click(screen.getByText('Review all 2 columns'))
  expect(screen.getByLabelText('Map Doctype')).toHaveValue('Doctype')
  expect(screen.getByRole('button',{name:'Save as new version'})).toBeDisabled()
  fireEvent.change(screen.getByLabelText('Map DocType'),{target:{value:'@class'}})
  fireEvent.click(screen.getByLabelText(/I reviewed/))
  fireEvent.click(screen.getByRole('button',{name:'Save as new version'}))
  await waitFor(()=>expect(change).toHaveBeenCalledWith(expect.objectContaining({status:'approved'})))
  expect(calls.mock.calls.filter(x=>x[1]?.method==='POST')).toHaveLength(1)
})

it('shows the P14_042 project notes, 92 columns, two locked restricted fields and requires the batch ID',async()=>{
  const headers=['ImageName','DocType','Header Language','Doctype','Mother Maiden Name',...Array.from({length:87},(_,i)=>'Field '+(i+1))]
  const columns=headers.map((header,i)=>({key:header,header,address:'Sheet1!'+String.fromCharCode(65+(i%26)),format:'',types:[],markers:[],zero_padded:false}))
  const mappings=Object.fromEntries(columns.map(c=>{const restricted=['Mother Maiden Name','Doctype'].includes(c.header);return [c.key, c.header==='ImageName'?'@filename':restricted?c.header:Object.keys({})[0]||c.header]}))
  const entry={name:'P14_042',version:1,project_id:'p14',status:'approved',built_in:true}
  const p={...entry,selected:'',choices:[],built_in:true,series_id:'',client_exception_confirmed:false,
    p14:{project:'P14_042',series:'63448',restricted_headers:['Mother Maiden Name','Doctype'],
      restricted_batch_prefixes:['63448.IDX.016','63448.IDX.018','63448.IDX.019','63448.IDX.020','63448.IDX.021','63448.IDX.023','63448.IDX.024'],
      scope_counts:{B:40,M:81,D:53,XM:76,XN:76,O:1},canonical_count:90},
    guide:{rules:[],warnings:[],placements:[],conditional_fields:[],definitions:Object.fromEntries(headers.map(h=>[h,{description:'Rule text for '+h}])),classification:{},checkpoints:[],prefixes:[]},
    reference:{name:'excelformat.xlsx'},guideline:{name:'P14_042_Consolidated_Extraction_Guidelines.pdf'},
    template:{sheets:[{name:'Sheet1',example_count:0}],columns},mappings}
  let body:any=null
  const calls=vi.fn(async(input:RequestInfo|URL,init?:RequestInit)=>{
    if(input==='/api/projects')return Response.json([entry])
    if(input==='/api/projects/p14/1')return Response.json(p)
    if(input==='/api/projects/p14/approve'){body=JSON.parse(String(init?.body));return Response.json({...p,status:'approved'})}
    throw Error(String(input))
  })
  vi.stubGlobal('fetch',calls)
  render(<Projects locked={false} onChange={vi.fn()}/>)
  fireEvent.click(await screen.findByRole('button',{name:'Customize format'}))
  expect(await screen.findByText('92 columns in workbook order')).toBeInTheDocument()
  expect(screen.getByText('Project notes')).toBeInTheDocument()
  expect(screen.getByText(/Baptism is keyed as Event Type Birth/)).toBeInTheDocument()
  expect(screen.getByText(/Batch-restricted fields:/)).toBeInTheDocument()
  expect(document.querySelectorAll('.project-columns > div')).toHaveLength(92)
  expect(screen.getAllByLabelText('Batch-restricted')).toHaveLength(2)
  const approve=screen.getByRole('button',{name:'Save as new version'})
  fireEvent.click(screen.getByLabelText(/I reviewed/))
  expect(approve).toBeDisabled()
  fireEvent.change(screen.getByLabelText('Batch / series ID'),{target:{value:'63448.IDX.016'}})
  expect(await screen.findByText(/Allowed: Mother Maiden Name/)).toBeInTheDocument()
  expect(approve).toBeDisabled()
  fireEvent.click(screen.getByLabelText(/I reviewed/))
  expect(approve).not.toBeDisabled()
  fireEvent.click(approve)
  await waitFor(()=>expect(body).not.toBeNull())
  expect(body.series_id).toBe('63448.IDX.016')
  expect(body.client_exception_confirmed).toBe(false)
  expect(body.version).toBe(1)
},20000)


it('opens the built-in format automatically without asking for guideline upload',async()=>{
  const entry={name:'P14_042',version:3,project_id:'p14',status:'approved',built_in:true}
  const columns=['ImageName','DocType'].map(key=>({key,header:key,address:'Sheet1!'+key,format:'',types:[],markers:[],zero_padded:false}))
  const profile={...entry,selected:'',choices:[],series_id:'63448',built_in:true,
    guide:{rules:[],warnings:[],placements:[],conditional_fields:[],definitions:{},classification:{},checkpoints:[],prefixes:[]},
    reference:{name:'excelformat.xlsx'},guideline:{name:'Guidelines.pdf'},
    template:{sheets:[{name:'Sheet1',example_count:0}],columns},mappings:{ImageName:'@filename',DocType:'@class'},
    p14:{project:'P14_042',series:'63448',restricted_headers:['Mother Maiden Name','Doctype'],restricted_batch_prefixes:['63448.IDX.016'],scope_counts:{},canonical_count:90}}
  const change=vi.fn()
  const calls=vi.fn(async(input:RequestInfo|URL)=>{
    if(input==='/api/projects')return Response.json([entry])
    if(input==='/api/projects/p14/3')return Response.json(profile)
    throw Error(String(input))
  })
  vi.stubGlobal('fetch',calls)
  render(<Projects locked={false} onChange={change}/>)
  expect(await screen.findByText('Built-in format ready — no upload needed')).toBeInTheDocument()
  expect(screen.queryByLabelText(/Guidelines · up to 3 documents/)).not.toBeInTheDocument()
  expect(screen.queryByRole('button',{name:/New project/})).not.toBeInTheDocument()
  await waitFor(()=>expect(change).toHaveBeenCalledWith(expect.objectContaining({built_in:true,status:'approved'})))
})
