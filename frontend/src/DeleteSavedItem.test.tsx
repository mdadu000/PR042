import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Projects } from './Projects'
import App from './App'

beforeEach(()=>{
  vi.stubGlobal('localStorage',{getItem:vi.fn(()=>null),setItem:vi.fn(),removeItem:vi.fn()})
})
afterEach(()=>{cleanup();vi.unstubAllGlobals()})

it.each([false,true])('confirms the selected project scope and clears the saved selection (all = %s)',async all=>{
  let versions=[2,1].map(version=>({name:'Archive',project_id:'test',version,status:'select',revision:'rev'}))
  const calls=vi.fn(async(input:RequestInfo|URL,init?:RequestInit)=>{
    if(init?.method==='DELETE'){
      versions=all?[]:versions.slice(1)
      return Response.json({deleted_versions:all?2:1})
    }
    if(input==='/api/projects')return Response.json(versions)
    if(input==='/api/projects/test/2')return Response.json({...versions[0],choices:['A','B'],
      guideline:{name:'guide.txt'},reference:{name:'ref.xlsx'}})
    throw Error(String(input))
  })
  vi.stubGlobal('fetch',calls)
  render(<Projects locked={false} onChange={vi.fn()}/>)
  fireEvent.click(await screen.findByRole('button',{name:'Delete project'}))
  expect(screen.getByText(/Delete version 2 .*Archive/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:'Cancel'}))
  expect(calls.mock.calls.filter(([,opts])=>opts?.method==='DELETE')).toHaveLength(0)
  fireEvent.click(screen.getByRole('button',{name:'Delete project'}))
  if(all)fireEvent.click(screen.getByLabelText(/Delete all 2 versions/))
  fireEvent.click(screen.getByRole('button',{name:all?'Delete project':'Delete version 2'}))
  await waitFor(()=>expect(screen.getByLabelText('Saved project')).toHaveValue(''))
  expect(calls).toHaveBeenCalledWith(all?'/api/projects/test':'/api/projects/test/2',
    {method:'DELETE',headers:{'If-Match':'rev'}})
  expect(localStorage.removeItem).toHaveBeenCalledWith('archive.project')
  expect(screen.queryByText(/Archive .* v2/)).toBeNull()
  expect(screen.queryAllByText(/Archive .* v1/)).toHaveLength(all?0:1)
})

// Legacy saved-guideline library UI test removed with the guidelines-first redesign.
