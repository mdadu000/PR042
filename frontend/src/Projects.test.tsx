import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import {afterEach,expect,it,vi} from 'vitest'
import {Projects} from './Projects'

afterEach(()=>{cleanup();vi.unstubAllGlobals()})
it('restores a review draft, keeps case-only labels distinct and saves the approved version',async()=>{
  const entry={name:'Archive',version:1,project_id:'unit',status:'review'}
  const p={...entry,selected:'Archive',choices:[],guide:{rules:[],warnings:[],placements:[],conditional_fields:[],definitions:{Doctype:{description:'abbreviation'}},classification:{Birth:{description:'birth records'}},checkpoints:[]},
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
  expect(await screen.findByText(/1 mapping to resolve/)).toBeInTheDocument()
  fireEvent.click(screen.getByText('Review all 2 columns'))
  expect(screen.getByLabelText('Map Doctype')).toHaveValue('Doctype')
  expect(screen.getByRole('button',{name:'Approve project'})).toBeDisabled()
  fireEvent.change(screen.getByLabelText('Map DocType'),{target:{value:'@class'}})
  fireEvent.click(screen.getByLabelText(/I reviewed/))
  fireEvent.click(screen.getByRole('button',{name:'Approve project'}))
  await waitFor(()=>expect(change).toHaveBeenCalledWith(expect.objectContaining({status:'approved'})))
  expect(calls.mock.calls.filter(x=>x[1]?.method==='POST')).toHaveLength(1)
})
