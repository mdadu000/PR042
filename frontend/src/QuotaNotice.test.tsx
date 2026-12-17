import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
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

describe('QuotaNotice modal', () => {
  it('shows provider, counts and next action, and explains when all configured providers are exhausted', () => {
    setup()
    const dialog = screen.getByRole('alertdialog')
    expect(dialog).toHaveAccessibleName('Provider limit reached')
    expect(screen.getByText('NVIDIA · nvidia:qwen')).toBeInTheDocument()
    expect(screen.getByText('Quota exhausted')).toBeInTheDocument()
    expect(screen.getByText(/80 images processed successfully/)).toBeInTheDocument()
    expect(screen.getByText(/20 remain/)).toBeInTheDocument()
    expect(screen.getByText(/All configured providers are exhausted/)).toBeInTheDocument()
    expect(screen.getByText(/\.env, restart the backend/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Open settings/ })).toBeInTheDocument()
  })

  it('Resume posts acknowledge_quota=true to the batch resume endpoint', async () => {
    const fetchMock = vi.fn(async () => Response.json({ queued: 20 }))
    vi.stubGlobal('fetch', fetchMock)
    const props = setup()
    fireEvent.click(screen.getByRole('button', { name: 'Resume' }))
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/batches/batch-1/resume?acknowledge_quota=true', { method: 'POST' }))
    await waitFor(() => expect(props.onResume).toHaveBeenCalledOnce())
  })

  it('Escape does not dismiss a paused batch, but dismisses a continuing failover notice', () => {
    const props = setup()
    fireEvent.keyDown(screen.getByRole('alertdialog'), { key: 'Escape' })
    expect(props.onDismiss).not.toHaveBeenCalled()
    cleanup()
    const continuing = setup({
      paused: false,
      quota: { ...quota, policy: 'failover', next_resume_at: null, remaining_eligible_providers: ['gemini'] },
    })
    expect(screen.getByText(/Continuing with gemini/)).toBeInTheDocument()
    fireEvent.keyDown(screen.getByRole('alertdialog'), { key: 'Escape' })
    expect(continuing.onDismiss).toHaveBeenCalledOnce()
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
    const dialog = screen.getByRole('alertdialog')
    expect(dialog).toHaveTextContent('Groq · groq:qwen-vision')
    expect(dialog).toHaveTextContent('Rate limit reached')
    expect(dialog).toHaveTextContent('Groq hit the limit. Switching to NVIDIA, Google Gemini.')
    expect(dialog).toHaveTextContent('Providers still available: NVIDIA, Google Gemini.')
    expect(screen.queryByRole('button', { name: 'Resume' })).not.toBeInTheDocument()
  })

  it('summarises the event for the persistent banner', () => {
    expect(quotaBannerText(quota, 80, 20)).toMatch(/NVIDIA \(nvidia:qwen\) · Quota exhausted · 80 processed · 20 remain/)
  })
})
