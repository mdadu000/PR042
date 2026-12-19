import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import App from './App'

const emptySettings = {
  api_key_configured: false, primary_provider: 'auto', primary_model: 'nvidia:qwen/qwen4-35b-a3b', fallback_model: 'nvidia/nemotron-3.5-super-vl-120b-a12b',
  max_concurrency: 3, requests_per_minute: 20, processing_mode: 'automatic', enable_fallback_model: false,
  provider_paused: false, max_batch_files: 1000, max_batch_mb: 2048, session_id: 'session-1',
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
    vi.mocked(localStorage.getItem).mockImplementation(key => key === 'historical-ai-batch' ? 'saved'
      : key === 'historical-ai-batch-session' ? 'session-1' : null)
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
    expect(await screen.findByRole('button', { name: 'Stop batch' })).toBeInTheDocument()
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel queued work' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Resume cancelled pages' }))
    await screen.findByRole('button', { name: 'Cancel queued work' })
    fireEvent.click(screen.getByRole('button', { name: 'Retry unsuccessful files' }))
    await waitFor(() => expect(posts).toEqual([base + '/cancel', base + '/resume', base + '/retry']))
    expect(screen.getByRole('button', { name: 'Draft Excel' })).toBeEnabled()
    expect(screen.getByText(/highlighted in red/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Completed Excel' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Partial Excel' })).not.toBeInTheDocument()
  })

  it('stops an active batch with Stop batch and then offers Resume batch', async () => {
    vi.mocked(localStorage.getItem).mockImplementation(key => key === 'historical-ai-batch' ? 'active'
      : key === 'historical-ai-batch-session' ? 'session-1' : null)
    const base = '/api/batches/active'
    let status = 'processing'
    const posts: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === 'POST') {
        posts.push(String(input))
        if (String(input).endsWith('/pause')) status = 'paused'
        return Response.json({ status })
      }
      if (input === '/api/settings') return Response.json(emptySettings)
      if (input === '/api/providers/configured') return Response.json({ names: ['nvidia', 'gemini', 'groq'] })
      if (input === '/api/projects') return Response.json([])
      if (input === base + '/results') return Response.json({ rows: [], verified: false })
      if (input === base) return Response.json({
        batch_id: 'active', status, total: 4, elapsed_seconds: 12, documents: [],
        counts: { failed: 0, queued: status === 'processing' ? 2 : 2, processing: 0, unresolved: 0, complete: status === 'paused' ? 2 : 0, cancelled: 0 },
        quota: { active: false, events: [], next_resume_at: null, policy: 'failover', remaining_eligible_providers: [] },
      })
      return Response.json({}, { status: 404 })
    }))
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: 'Stop batch' }))
    await waitFor(() => expect(posts).toEqual([base + '/pause']))
    expect(await screen.findByRole('button', { name: 'Resume batch' })).toBeInTheDocument()
  })

  it('does not restore old work after an application restart and resumes it from batch history', async () => {
    vi.mocked(localStorage.getItem).mockImplementation(key => key === 'historical-ai-batch' ? 'old'
      : key === 'historical-ai-batch-session' ? 'old-session' : null)
    const posts: string[] = []
    const requested: string[] = []
    const historyEntry = {
      id: 'old', status: 'paused', total: 5, created_at: '2026-12-18 10:00:00', complete: 2,
      failed: 0, unresolved: 1, queued: 2, processing: 0, quota_events: 0,
    }
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      requested.push(url)
      if (init?.method === 'POST') { posts.push(url); return Response.json({ queued: 2 }) }
      if (url === '/api/settings') return Response.json({ ...emptySettings, session_id: 'session-2' })
      if (url === '/api/providers/configured') return Response.json({ names: ['nvidia', 'gemini', 'groq'] })
      if (url === '/api/projects') return Response.json([])
      if (url === '/api/batches') return Response.json({ batches: [historyEntry] })
      return Response.json({}, { status: 404 })
    }))
    render(<App />)
    expect(screen.getByText(/No statistics are shown until there is real processing data/i)).toBeInTheDocument()
    await waitFor(() => expect(localStorage.removeItem).toHaveBeenCalledWith('historical-ai-batch'))
    expect(localStorage.removeItem).toHaveBeenCalledWith('historical-ai-batch-session')
    expect(requested).not.toContain('/api/batches/old')
    fireEvent.click(screen.getByRole('button', { name: /Batch history/ }))
    expect(await screen.findByText('paused')).toBeInTheDocument()
    fireEvent.click(await screen.findByRole('button', { name: 'Resume' }))
    await waitFor(() => expect(posts).toContain('/api/batches/old/resume?acknowledge_quota=true'))
  })

  it('shows the quota notice at the top right for a paused quota batch, and resumes with acknowledgement', async () => {
    vi.mocked(localStorage.getItem).mockImplementation(key => key === 'historical-ai-batch' ? 'quota'
      : key === 'historical-ai-batch-session' ? 'session-1' : null)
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
    const notice = await screen.findByRole('status', { name: 'Provider limit reached' })
    expect(notice).toHaveClass('quota-notice')
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Provider status' })).toHaveTextContent('NVIDIA')
    expect(screen.getByRole('region', { name: 'Provider status' })).toHaveTextContent('Google Gemini')
    expect(screen.getByRole('region', { name: 'Provider status' })).toHaveTextContent('Groq')
    expect(screen.getByRole('region', { name: 'Provider status' })).toHaveTextContent('exhausted')
    expect(within(notice).getByText(/80 images processed successfully/)).toBeInTheDocument()
    expect(within(notice).getByText(/20 remain/)).toBeInTheDocument()
    expect(within(notice).getByText(/NVIDIA hit the limit/)).toBeInTheDocument()
    fireEvent.click(within(notice).getByRole('button', { name: 'Resume' }))
    await waitFor(() => expect(posts).toContain(base + '/resume?acknowledge_quota=true'))
  })
})
