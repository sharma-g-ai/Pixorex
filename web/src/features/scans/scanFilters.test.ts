import { describe, expect, it } from 'vitest'
import {
  ALL_STATUSES,
  DEFAULT_FILTERS,
  filtersFromParams,
  isFiltered,
  paramsFromFilters,
  scanQuery,
  scanStatus,
} from './scanFilters'

const read = (query: string) => filtersFromParams(new URLSearchParams(query))

describe('scan filters in the address', () => {
  it('GIVEN no parameters THEN the page opens on submitted scans, newest first', () => {
    expect(read('')).toEqual(DEFAULT_FILTERS)
    expect(isFiltered(read(''))).toBe(false)
    expect(paramsFromFilters(DEFAULT_FILTERS).toString()).toBe('')
  })

  it('GIVEN several statuses, schemas and people THEN keeps them all', () => {
    expect(
      read('status=discarded&status=submitted&schema=t1&schema=t2&by=u1&sort=oldest_first'),
    ).toEqual({
      status: ['submitted', 'discarded'], // always in the same order
      schemas: ['t1', 't2'],
      capturedBy: ['u1'],
      from: '',
      to: '',
      search: '',
      sort: 'oldest_first',
    })
  })

  it('GIVEN status=any THEN the status filter is cleared', () => {
    expect(read('status=any').status).toEqual([])
    expect(isFiltered(read('status=any'))).toBe(true)
  })

  it('GIVEN rubbish or an old approval status THEN falls back to the opening view', () => {
    expect(read('status=approved').status).toEqual(['submitted'])
    expect(read('from=yesterday&to=2026-13')).toEqual(DEFAULT_FILTERS)
    expect(read('sort=sideways').sort).toBe('newest_first')
  })

  it('GIVEN any filters THEN writing then reading them gives the same filters', () => {
    const cases = [
      { ...DEFAULT_FILTERS, status: [] },
      { ...DEFAULT_FILTERS, status: ALL_STATUSES },
      { ...DEFAULT_FILTERS, from: '2026-11-01', to: '2026-11-18', search: 'SN 1' },
      { ...DEFAULT_FILTERS, schemas: ['a', 'b'], capturedBy: ['x'], sort: 'oldest_first' as const },
    ]
    for (const filters of cases) {
      expect(filtersFromParams(paramsFromFilters(filters))).toEqual(filters)
    }
  })
})

describe('scan filters as a request', () => {
  it('sends only the filters in use, and the unit when there is one', () => {
    expect(scanQuery(DEFAULT_FILTERS, 'p04')).toEqual({
      bu_id: 'p04',
      review_status: ['submitted'],
      sort: 'newest_first',
    })
    expect(scanQuery({ ...DEFAULT_FILTERS, status: [] }, null)).toEqual({ sort: 'newest_first' })
  })
})

describe('scan status', () => {
  it('GIVEN no review status THEN the scan is not submitted', () => {
    expect(scanStatus(null)).toEqual({ label: 'Not submitted', tone: 'warning' })
    expect(scanStatus('submitted')).toEqual({ label: 'Submitted', tone: 'success' })
    expect(scanStatus('closed').label).toBe('Closed')
  })
})
