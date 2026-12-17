import { cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { ProviderStatus, formatCooldown } from './ProviderStatus'

afterEach(() => cleanup())

describe('ProviderStatus indicator', () => {
  it('shows the three configured providers with live states', () => {
    const until = Math.floor(Date.now() / 1000) + 600
    render(<ProviderStatus configured={['nvidia', 'gemini', 'groq']} states={[
      { provider: 'nvidia', state: 'exhausted', until: null, reason: 'daily quota' },
      { provider: 'gemini', state: 'busy', until: null, reason: '1 call in flight' },
      { provider: 'groq', state: 'cooldown', until },
    ]} />)
    const list = screen.getByRole('region', { name: 'Provider status' })
    const items = within(list).getAllByRole('listitem')
    expect(items).toHaveLength(3)
    expect(items[0]).toHaveTextContent('NVIDIA')
    expect(items[0]).toHaveTextContent('exhausted')
    expect(items[0]).toHaveAttribute('data-state', 'exhausted')
    expect(items[1]).toHaveTextContent('Google Gemini')
    expect(items[1]).toHaveTextContent('busy')
    expect(items[2]).toHaveTextContent('Groq')
    expect(items[2]).toHaveTextContent(formatCooldown(until))
    expect(formatCooldown(until)).toMatch(/^cooldown until \d{2}:\d{2}$/)
  })

  it('shows a ready provider when there is no cooldown or batch yet', () => {
    render(<ProviderStatus configured={['nvidia', 'gemini']} />)
    const list = screen.getByRole('region', { name: 'Provider status' })
    expect(within(list).getAllByRole('listitem')[0]).toHaveTextContent('NVIDIA')
    expect(within(list).getAllByRole('listitem')[0]).toHaveTextContent('ready')
    expect(within(list).getAllByRole('listitem')[1]).toHaveTextContent('ready')
  })
})
