import { describe, expect, it } from 'vitest'
import { filterRecords, formatBytes, formatDuration, recordFields, recordValue } from './utils'

describe('dashboard data formatting', () => {
  it('formats aggregate sizes and elapsed times', () => {
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(1536)).toBe('1.5 KB')
    expect(formatDuration(3661)).toBe('1h 1m')
    expect(formatDuration(null)).toBe('—')
  })

  it('searches dynamic unicode and nested values', () => {
    const rows = [{ name: 'Élodie García', home: { city: 'Łódź' }, _page: 1 }, { name: 'Amina', home: null }]
    expect(filterRecords(rows, 'łódź')).toHaveLength(1)
    expect(filterRecords(rows, 'amina')).toHaveLength(1)
    expect(recordFields(rows)).toEqual(['name', 'home'])
    expect(recordValue({ city: 'Łódź' })).toBe('{"city":"Łódź"}')
  })
})
