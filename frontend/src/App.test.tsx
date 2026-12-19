import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import App from './App'

const emptySettings = {
  api_key_configured: false, primary_provider: 'auto', primary_model: 'nvidia:qwen/qwen4-35b-a3b', fallback_model: 'nvidia/nemotron-3.5-super-vl-120b-a12b',
  max_concurrency: 3, requests_per_minute: 20, processing_mode: 'automatic', enable_fallback_model: false,
  provider_paused: false, max_batch_files: 1000, max_batch_mb: 2048,
  usage: { requests_with_usage: 0, prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 }, providers: [],
  configured_providers: ['nvidia', 'gemini', 'groq'],
}

beforeEach(() => {
  vi.stubGlobal('localStorage', { getItem: vi.fn(() => null), setItem: vi.fn(), removeItem: vi.fn(), clear: vi.fn() })
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url === '/api/settings') return Response.json(emptySettings)
    if (url === '/api/providers/configured') return Response.json({ names: ['nvidia', 'gemini', 'groq'], priority: ['nvidia', 'gemini', 'groq'] })
    if (url === '/api/projects' || url === '/api/batches') return Response.json([])
    return Response.json({}, { status: 404 })
  }))
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

describe('single projects-first dashboard', () => {
  it('shows the automatic workflow, project panel and a real empty progress state', async () => {
    render(<App />)
    expect(await screen.findByRole('heading', { name: /From archive to organized records/i })).toBeInTheDocument()
    expect(await screen.findByRole('heading', { name: 'Project' })).toBeInTheDocument()
    expect(screen.getByText('Automatic AI processing')).toBeInTheDocument()
    expect(screen.getByText(/No statistics are shown until there is real processing data/i)).toBeInTheDocument()
    expect(screen.getByText('Provider not configured')).toBeInTheDocument()
    // The legacy advanced guideline workflow is gone from the UI.
    expect(screen.queryByText('Advanced guideline tools')).not.toBeInTheDocument()
    expect(screen.queryByText('Interpret guidelines')).not.toBeInTheDocument()
  })

  it('opens compact settings without exposing a key value', async () => {
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: 'Open settings' }))
    expect(await screen.findByRole('dialog', { name: 'Provider settings' })).toBeInTheDocument()
    expect(screen.getByText(/Add NVIDIA_API_KEY to the project \.env, then restart the backend/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Test connection' })).toBeDisabled()
  })
})

describe('built-in P14_042 format', () => {
  it('prefills the series and bypass for the built-in format without guideline upload', async () => {
    const builtInSettings = { ...emptySettings, api_key_configured: true, verified_models: ['nvidia:qwen/qwen4-35b-a3b'],
      maximum: 32, enable_all_verified_models: true }
    const entry = { name: 'P14_042', version: 3, project_id: 'p14', status: 'approved', built_in: true }
    const profile = { ...entry, selected: '', choices: [], series_id: '63448', client_exception_confirmed: false, built_in: true,
      p14: { project: 'P14_042', series: '63448', restricted_headers: ['Mother Maiden Name', 'Doctype'],
        restricted_batch_prefixes: ['63448.IDX.016'], scope_counts: {}, canonical_count: 90 },
      guide: { rules: [], warnings: [], placements: [], conditional_fields: [], definitions: {}, classification: {}, checkpoints: [], prefixes: [] },
      reference: { name: 'excelformat.xlsx' }, guideline: { name: 'Guidelines.pdf' },
      template: { sheets: [{ name: 'Sheet1', example_count: 0 }], columns: [] }, mappings: {} }
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      if (input === '/api/settings') return Response.json(builtInSettings)
      if (input === '/api/providers/configured') return Response.json({ names: ['nvidia'], priority: ['nvidia'] })
      if (input === '/api/projects') return Response.json([entry])
      if (input === '/api/projects/p14/3') return Response.json(profile)
      if (input === '/api/batches') return Response.json([])
      return Response.json({}, { status: 404 })
    }))
    render(<App />)
    expect(await screen.findByText('Built-in format ready — no upload needed')).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: /Batch \/ series ID/ })).toHaveValue('63448')
    expect(screen.getByRole('checkbox', { name: /Bypass the Appendix A/ })).toBeChecked()
    expect(screen.queryByLabelText(/Guidelines · up to 3 documents/)).not.toBeInTheDocument()
  })
})

describe('batch controls', () => {
  it('uses a single API prefix for cancellation, retry and resume', async () => {
    vi.mocked(localStorage.getItem).mockReturnValue('saved')
    const base = '/api/batches/saved'
    let status = 'processing'
    const posts: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === 'POST') {
        posts.push(String(input))
        status = String(input).endsWith('/cancel') ? 'cancelled' : 'processing'
        return Response.json({})
      }
      if (input === '/api/settings') return Response.json(emptySettings)
      if (input === '/api/providers/configured') return Response.json({ names: ['nvidia', 'gemini', 'groq'] })
      if (input === '/api/projects') return Response.json([])
      if (input === base + '/results') return Response.json({ rows: [], verified: false })
      if (input === base) return Response.json({
        batch_id: 'saved', status, total: 2, elapsed_seconds: 12, documents: [
          { id: 'doc', source_name: '001.png', status: 'failed', attempts: 1, error: 'Provider timed out.' }],
        counts: { failed: 1, queued: status === 'processing' ? 1 : 0, processing: 0, unresolved: 0, complete: 0, cancelled: status === 'cancelled' ? 1 : 0 },
        quota: { active: false, events: [], next_resume_at: null, policy: 'failover', remaining_eligible_providers: [] },
      })
      return Response.json({}, { status: 404 })
    }))
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel queued work' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Resume cancelled pages' }))
    await screen.findByRole('button', { name: 'Cancel queued work' })
    fireEvent.click(screen.getByRole('button', { name: 'Retry unsuccessful files' }))
    await waitFor(() => expect(posts).toEqual([base + '/cancel', base + '/resume', base + '/retry']))
    expect(screen.getByRole('button', { name: 'Draft Excel' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Completed Excel' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Partial Excel' })).not.toBeInTheDocument()
  })

  it('shows the quota modal and persistent banner for a paused quota batch, and resumes with acknowledgement', async () => {
    vi.mocked(localStorage.getItem).mockReturnValue('quota')
    const base = '/api/batches/quota'
    const posts: string[] = []
    const quota = {
      active: true, policy: 'pause', next_resume_at: null, remaining_eligible_providers: [],
      providers: [
        { provider: 'nvidia', state: 'exhausted', until: null, reason: 'daily quota' },
        { provider: 'gemini', state: 'exhausted', until: null, reason: 'daily quota' },
        { provider: 'groq', state: 'exhausted', until: null, reason: 'daily quota' },
      ],
      events: [{ provider: 'nvidia', model: 'nvidia:qwen', kind: 'quota_exhausted', detail: { reason: 'daily quota' }, at: 100 }],
    }
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === 'POST') { posts.push(String(input)); return Response.json({ queued: 20 }) }
      if (input === '/api/settings') return Response.json(emptySettings)
      if (input === '/api/providers/configured') return Response.json({ names: ['nvidia', 'gemini', 'groq'] })
      if (input === '/api/projects') return Response.json([])
      if (input === base + '/results') return Response.json({ rows: [], verified: false })
      if (input === base) return Response.json({
        batch_id: 'quota', status: 'paused_quota', total: 100, elapsed_seconds: 60, documents: [],
        counts: { complete: 80, queued: 20, processing: 0, failed: 0, unresolved: 0, cancelled: 0 },
        paused_reason: 'nvidia daily quota exhausted', quota,
      })
      return Response.json({}, { status: 404 })
    }))
    render(<App />)
    expect(await screen.findByRole('alertdialog', { name: 'Provider limit reached' })).toBeInTheDocument()
    expect(screen.getAllByText(/80 processed · 20 remain/).length).toBeGreaterThan(0)
    expect(screen.getByRole('region', { name: 'Provider status' })).toHaveTextContent('NVIDIA')
    expect(screen.getByRole('region', { name: 'Provider status' })).toHaveTextContent('Google Gemini')
    expect(screen.getByRole('region', { name: 'Provider status' })).toHaveTextContent('Groq')
    expect(screen.getByRole('region', { name: 'Provider status' })).toHaveTextContent('exhausted')
    expect(within(screen.getByRole('alertdialog')).getByText(/NVIDIA hit the limit/)).toBeInTheDocument()
    fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Resume' }))
    await waitFor(() => expect(posts).toContain(base + '/resume?acknowledge_quota=true'))
  })
})
