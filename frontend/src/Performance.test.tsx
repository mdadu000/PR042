import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { useState } from 'react'
import { ModelPool } from './Performance'

afterEach(()=>{cleanup();vi.restoreAllMocks();vi.unstubAllGlobals()})
const verified=Array.from({length:20},(_,i)=>'provider:vision-'+i)
const checked=vi.fn(async()=>{})
function Example(){
  const [models,select]=useState<string[]>([])
  return <ModelPool verified={verified} max={32} selected={models} select={select}
    mode="maximum" setMode={vi.fn()} automatic fallback setAutomatic={vi.fn()} setFallback={vi.fn()}
    candidates={['provider:vision-1','provider:text']} onChecked={checked}/>
}

it('selects the full verified pool and allows a genuinely empty selection',()=>{
  render(<Example/>)
  expect(screen.getByLabelText('Processing mode')).toHaveValue('maximum')
  fireEvent.click(screen.getByText('Select all verified vision models'))
  expect(screen.getByText('20 selected')).toBeInTheDocument()
  for(const key of verified)expect(screen.getByLabelText(key)).toBeChecked()
  expect(screen.queryByLabelText('provider:text')).toBeNull()
  fireEvent.click(screen.getByText('Deselect all'))
  expect(screen.getByText('0 selected')).toBeInTheDocument()
  for(const key of verified)expect(screen.getByLabelText(key)).not.toBeChecked()
})

it('requests confirmation and tests each configured capability once',async()=>{
  const confirm=vi.spyOn(window,'confirm').mockReturnValueOnce(false).mockReturnValue(true)
  const fetch=vi.fn(async()=>Response.json({valid:true}))
  vi.stubGlobal('fetch',fetch)
  render(<Example/>)
  const button=screen.getByText('Test all configured models')
  fireEvent.click(button)
  expect(confirm).toHaveBeenCalledWith(expect.stringMatching(/up to 2/))
  expect(fetch).not.toHaveBeenCalled()
  fireEvent.click(button)
  await waitFor(()=>expect(checked).toHaveBeenCalledOnce())
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(fetch).toHaveBeenLastCalledWith('/api/provider/verify',expect.objectContaining({method:'POST',
    body:JSON.stringify({model:'provider:text',free_synthetic_request_authorized:true})}))
})
