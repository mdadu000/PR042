import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { DeleteSavedItem } from './DeleteSavedItem'

afterEach(()=>{cleanup()})

it.each([false,true])('confirms project deletion scope and reports all = %s',all=>{
  const onDelete=vi.fn()
  render(<DeleteSavedItem kind="project" name="Archive" version={2} count={2} onDelete={onDelete}/>)
  fireEvent.click(screen.getByRole('button',{name:'Delete project'}))
  expect(screen.getByText(/Delete version 2 .*Archive/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:'Cancel'}))
  expect(onDelete).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button',{name:'Delete project'}))
  if(all)fireEvent.click(screen.getByLabelText(/Delete all 2 versions/))
  fireEvent.click(screen.getByRole('button',{name:all?'Delete project':'Delete version 2'}))
  expect(onDelete).toHaveBeenCalledWith(all)
})

// Legacy saved-guideline library UI test removed with the guidelines-first redesign.
