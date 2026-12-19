import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ComponentProps } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { QuotaNotice, quotaBannerText, type QuotaInfo } from './QuotaNotice'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const quota: QuotaInfo = {
  active: true,
  policy: 'pause',
  next_resume_at: null,
  remaining_eligible_providers: [],
  events: [{ provider: 'nvidia', model: 'nvidia:qwen', kind: 'quota_exhausted', detail: { reason: 'daily quota' }, at: 100 }],
}

function setup(overrides: Partial<ComponentProps<typeof QuotaNotice>> = {}) {
  const props = {
    batchId: 'batch-1', quota, completed: 80, remaining: 20, paused: true,
    onResume: vi.fn(), onDismiss: vi.fn(), onViewDetails: vi.fn(), onOpenSettings: vi.fn(), ...overrides,
  }
  render(<QuotaNotice {...props} />)
  return props
}

describe('QuotaNotice top-right notification', () => {
  it('shows provider, counts and next action as a non-modal notice', () => {
    setup()
    const notice = screen.getByRole('status', { name: 'Provider limit reached' })
    expect(notice).toHaveClass('quota-notice')
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(document.querySelector('.modal-backdrop')).toBeNull()
    expect(within(notice).getByText('NVIDIA · nvidia:qwen')).toBeInTheDocument()
    expect(within(notice).getByText('Quota exhausted')).toBeInTheDocument()
    expect(within(notice).getByText(/80 images processed successfully/)).toBeInTheDocument()
    expect(within(notice).getByText(/20 remain/)).toBeInTheDocument()
    expect(within(notice).getByText(/All configured providers are exhausted/)).toBeInTheDocument()
    expect(within(notice).getByText(/\.env, restart the backend/)).toBeInTheDocument()
    expect(within(notice).getByRole('button', { name: /Open settings/ })).toBeInTheDocument()
  })

  it('Resume posts acknowledge_quota=true to the batch resume endpoint', async () => {
    const fetchMock = vi.fn(async () => Response.json({ queued: 20 }))
    vi.stubGlobal('fetch', fetchMock)
    const props = setup()
    fireEvent.click(screen.getByRole('button', { name: 'Resume' }))
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/batches/batch-1/resume?acknowledge_quota=true', { method: 'POST' }))
    await waitFor(() => expect(props.onResume).toHaveBeenCalledOnce())
  })

  it('keeps the paused notice without a dismiss control, while a continuing failover notice can be dismissed', () => {
    const props = setup()
    expect(screen.queryByRole('button', { name: /Dismiss/ })).not.toBeInTheDocument()
    cleanup()
    const continuing = setup({
      paused: false,
      quota: { ...quota, policy: 'failover', next_resume_at: null, remaining_eligible_providers: ['gemini'] },
    })
    const notice = screen.getByRole('status', { name: 'Provider limit reached' })
    expect(within(notice).getByText(/Continuing with gemini/)).toBeInTheDocument()
    fireEvent.click(within(notice).getByRole('button', { name: 'Dismiss' }))
    expect(continuing.onDismiss).toHaveBeenCalledOnce()
    expect(props.onDismiss).not.toHaveBeenCalled()
  })

  it('names the provider that hit the limit and says which provider took over', () => {
    setup({
      paused: false,
      quota: {
        active: true, policy: 'failover', next_resume_at: null,
        remaining_eligible_providers: ['nvidia', 'gemini'],
        events: [{ provider: 'groq', model: 'groq:qwen-vision', kind: 'rate_limited', detail: { reason: 'tokens per minute' }, at: 100 }],
      },
      completed: 40, remaining: 12,
    })
    const notice = screen.getByRole('status', { name: 'Provider limit reached' })
    expect(notice).toHaveTextContent('Groq · groq:qwen-vision')
    expect(notice).toHaveTextContent('Rate limit reached')
    expect(notice).toHaveTextContent('Groq hit the limit. Switching to NVIDIA, Google Gemini.')
    expect(notice).toHaveTextContent('Providers still available: NVIDIA, Google Gemini.')
    expect(screen.queryByRole('button', { name: 'Resume' })).not.toBeInTheDocument()
  })

  it('summarises the event for the persistent banner', () => {
    expect(quotaBannerText(quota, 80, 20)).toMatch(/NVIDIA \(nvidia:qwen\) · Quota exhausted · 80 processed · 20 remain/)
  })
})
