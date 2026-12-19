import { useState } from 'react'
import { AlertCircle, ArrowRight, RefreshCw, Settings as SettingsIcon, X } from 'lucide-react'

export type QuotaEvent = {
  provider: string
  model: string
  kind: string
  detail?: Record<string, unknown>
  at: number
}
export type ProviderState = {
  provider: string
  state: 'ready' | 'busy' | 'cooldown' | 'exhausted' | string
  until?: number | null
  reason?: string
}
export type QuotaInfo = {
  active: boolean
  events: QuotaEvent[]
  next_resume_at: number | null
  policy: string
  remaining_eligible_providers: string[]
  providers?: ProviderState[]
}

const PROVIDER_LABELS: Record<string, string> = {
  nvidia: 'NVIDIA',
  gemini: 'Google Gemini',
  groq: 'Groq',
}

export function providerLabel(name: string): string {
  return PROVIDER_LABELS[name.toLowerCase()] || name
}

const REASONS: Record<string, string> = {
  rate_limited: 'Rate limit reached',
  quota_exhausted: 'Quota exhausted',
  billing: 'Credits or billing limit reached',
  local_window: 'Local request window full',
  all_providers_unavailable: 'All configured providers unavailable',
}

export function quotaReason(kind: string): string {
  return REASONS[kind] || 'Provider limit reached'
}

export function quotaNextAction(quota: QuotaInfo, paused: boolean): string {
  const latest = quota.events[0]
  const who = latest && latest.provider !== 'all' ? providerLabel(latest.provider) : 'A configured provider'
  const remaining = quota.remaining_eligible_providers.map(providerLabel)
  if (paused) {
    if (!remaining.length) {
      return `${who} hit the limit. All configured providers are exhausted or cooling down. Add or update API keys in .env, restart the backend, then resume. Only providers with keys in .env are used.`
    }
    return `${who} hit the limit. The batch is paused. Resume when the limit resets or another configured provider is ready.`
  }
  if (quota.next_resume_at && !remaining.length) {
    return `${who} hit the limit. Waiting until ${new Date(quota.next_resume_at * 1000).toLocaleTimeString()} to retry automatically.`
  }
  if (remaining.length) {
    return `${who} hit the limit. Switching to ${remaining.join(', ')}. Continuing with ${quota.remaining_eligible_providers.join(', ')}.`
  }
  return `${who} hit the limit. Waiting for an eligible configured provider.`
}

export function quotaBannerText(quota: QuotaInfo, completed: number, remaining: number): string {
  const latest = quota.events[0]
  const who = latest && latest.provider !== 'all'
    ? `${providerLabel(latest.provider)} (${latest.model}) · ${quotaReason(latest.kind)}`
    : 'Provider limit reached'
  return `${who} · ${completed} processed · ${remaining} remain · policy ${quota.policy}`
}

type Props = {
  batchId: string
  quota: QuotaInfo
  completed: number
  remaining: number
  paused: boolean
  onResume: () => void | Promise<void>
  onDismiss: () => void
  onViewDetails: () => void
  onOpenSettings: () => void
}

export function QuotaNotice({ batchId, quota, completed, remaining, paused, onResume, onDismiss, onViewDetails, onOpenSettings }: Props) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  if (!quota.active) return null
  const latest = quota.events[0]
  const noProviders = paused && quota.remaining_eligible_providers.length === 0
  const hit = latest && latest.provider !== 'all' ? latest.provider : ''

  async function resume() {
    setBusy(true); setError('')
    try {
      const response = await fetch(`/api/batches/${encodeURIComponent(batchId)}/resume?acknowledge_quota=true`, { method: 'POST' })
      const body = await response.json().catch(() => ({}))
      if (!response.ok) throw new Error(body.detail || `Resume failed (${response.status})`)
      await onResume()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Resume failed.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <aside className="quota-notice" role="status" aria-live="polite" aria-label="Provider limit reached"
      aria-describedby="quota-description">
      <div className="quota-notice-head">
        <div>
          <p className="eyebrow">PROVIDER LIMIT</p>
          <h2 id="quota-title">Provider limit reached</h2>
        </div>
        {!paused && <button type="button" className="icon-button" onClick={onDismiss} aria-label="Dismiss quota notice"><X size={18} /></button>}
      </div>
      <div className="quota-notice-source">
        <AlertCircle size={18} />
        <div>
          <b>{latest && latest.provider !== 'all' ? `${providerLabel(latest.provider)} · ${latest.model}` : 'Configured provider'}</b>
          <span>{latest ? quotaReason(latest.kind) : 'Provider limit reached'}</span>
        </div>
      </div>
      <p id="quota-description">
        {completed} image{completed === 1 ? '' : 's'} processed successfully · {remaining} remain.
        Saved records are safe. Remaining images stay queued and are not lost.
      </p>
      <p>{quotaNextAction(quota, paused)}</p>
      {hit && quota.remaining_eligible_providers.length > 0 &&
        <p className="micro-copy">Limit source: {providerLabel(hit)}. Providers still available: {quota.remaining_eligible_providers.map(providerLabel).join(', ')}.</p>}
      <p className="micro-copy">Continuation policy: {quota.policy}{latest?.detail?.reason ? ` · ${String(latest.detail.reason)}` : ''}</p>
      {error && <p className="validation-note" role="alert">{error}</p>}
      <div className="quota-notice-actions">
        {noProviders && <button type="button" className="button button-outline small" onClick={onOpenSettings}><SettingsIcon size={15} /> Open settings</button>}
        <button type="button" className="button button-quiet small" onClick={onViewDetails}>View details <ArrowRight size={14} /></button>
        {!paused && <button type="button" className="button button-quiet small" onClick={onDismiss}>Dismiss</button>}
        {paused && <button type="button" className="button button-primary small" disabled={busy} onClick={() => void resume()}><RefreshCw size={15} /> {busy ? 'Resuming…' : 'Resume'}</button>}
      </div>
    </aside>
  )
}
