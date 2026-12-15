export type RecordRow = Record<string, unknown>

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  const exp = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1)
  const value = bytes / 1024 ** exp
  return `${value >= 10 || exp === 0 ? value.toFixed(0) : value.toFixed(1)} ${units[exp]}`
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return '—'
  const value = Math.floor(seconds)
  const hours = Math.floor(value / 3600)
  const minutes = Math.floor((value % 3600) / 60)
  const secs = value % 60
  if (hours) return `${hours}h ${minutes}m`
  if (minutes) return `${minutes}m ${secs}s`
  return `${secs}s`
}

function searchable(value: unknown): string {
  if (value == null) return ''
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

export function filterRecords(rows: RecordRow[], query: string): RecordRow[] {
  const needle = query.trim().toLocaleLowerCase()
  if (!needle) return rows
  return rows.filter(row => Object.values(row).some(value => searchable(value).toLocaleLowerCase().includes(needle)))
}

export function recordFields(rows: RecordRow[]): string[] {
  const hidden = new Set(['_source_filename', '_page', '_evidence', '_ai_status', '_unresolved_reason'])
  return [...new Set(rows.flatMap(row => Object.keys(row).filter(key => !hidden.has(key))))]
}

export function recordValue(value: unknown): string {
  if (value == null || value === '') return '—'
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}
