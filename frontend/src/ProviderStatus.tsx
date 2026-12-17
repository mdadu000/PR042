import { providerLabel, type ProviderState } from './QuotaNotice'

export function formatCooldown(until?: number | null): string {
  if (!until || !Number.isFinite(until)) return ''
  const date = new Date(until * 1000)
  const hh = String(date.getHours()).padStart(2, '0')
  const mm = String(date.getMinutes()).padStart(2, '0')
  return `cooldown until ${hh}:${mm}`
}

export function providerStateText(state?: ProviderState): string {
  if (!state) return 'ready'
  if (state.state === 'cooldown') return formatCooldown(state.until) || 'cooldown'
  if (state.state === 'exhausted') return 'exhausted'
  if (state.state === 'busy') return 'busy'
  return 'ready'
}

type Props = {
  configured: string[]
  states?: ProviderState[]
}

export function ProviderStatus({ configured, states }: Props) {
  const names = configured.length ? configured : (states || []).map(item => item.provider)
  if (!names.length) {
    return <section className="provider-status" aria-label="Provider status">
      <p className="eyebrow">CONFIGURED PROVIDERS</p>
      <p className="micro-copy">No provider keys are configured. Add keys to .env and restart the backend.</p>
    </section>
  }
  return <section className="provider-status" aria-label="Provider status">
    <p className="eyebrow">CONFIGURED PROVIDERS</p>
    <ul className="provider-status-list">
      {names.map(name => {
        const state = (states || []).find(item => item.provider.toLowerCase() === name.toLowerCase())
        const kind = providerStateText(state)
        return <li key={name} data-provider={name.toLowerCase()} data-state={kind.split(' ')[0]}>
          <b>{providerLabel(name)}</b>
          <span className={`provider-state provider-state-${kind.split(' ')[0]}`} title={state?.reason || ''}>{kind}</span>
        </li>
      })}
    </ul>
  </section>
}
