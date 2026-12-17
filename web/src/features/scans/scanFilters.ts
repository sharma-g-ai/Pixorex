import type { ReviewStatus, ScanQuery } from '../../api/scans'
import type { BadgeStatus } from '../../components/Badge'

export type StatusFilter = NonNullable<ScanQuery['review_status']>[number]
export type SortOrder = NonNullable<ScanQuery['sort']>

/** The filters in the table's column headers. An empty list means no filter on that column. */
export interface ScanFilters {
  status: StatusFilter[]
  /** Schema (equipment type) ids. */
  schemas: string[]
  /** Technician user ids. */
  capturedBy: string[]
  /** YYYY-MM-DD, Indian days, both ends included; '' = no limit. */
  from: string
  to: string
  search: string
  sort: SortOrder
}

export const ALL_STATUSES: StatusFilter[] = ['submitted', 'not_submitted', 'closed', 'discarded']

export const statusLabels: Record<StatusFilter, string> = {
  submitted: 'Submitted',
  not_submitted: 'Not submitted',
  closed: 'Closed',
  discarded: 'Discarded',
}

/** A scan has no review status until the technician submits it. */
export function scanStatus(status: ReviewStatus): BadgeStatus {
  return {
    label: statusLabels[status ?? 'not_submitted'],
    tone: status === 'submitted' ? 'success' : status === null ? 'warning' : 'neutral',
  }
}

/** The page opens on submitted scans, newest first. */
export const DEFAULT_FILTERS: ScanFilters = {
  status: ['submitted'],
  schemas: [],
  capturedBy: [],
  from: '',
  to: '',
  search: '',
  sort: 'newest_first',
}

const DAY = /^\d{4}-\d{2}-\d{2}$/

/**
 * The filters held in the page address, so a link opens the list already filtered and a
 * reload keeps it.
 *   status   repeated; absent = submitted; "any" = the status filter was cleared
 *   schema   repeated schema ids        by   repeated technician ids
 *   from, to YYYY-MM-DD (captured days)  q    search text     sort oldest_first (absent: newest)
 */
export function filtersFromParams(params: URLSearchParams): ScanFilters {
  let status = DEFAULT_FILTERS.status
  if (params.has('status')) {
    const asked = params.getAll('status')
    status = asked.includes('any') ? [] : ALL_STATUSES.filter((s) => asked.includes(s))
    if (status.length === 0 && !asked.includes('any')) status = DEFAULT_FILTERS.status
  }
  const day = (key: string) => {
    const value = params.get(key) ?? ''
    return DAY.test(value) ? value : ''
  }
  return {
    status,
    schemas: params.getAll('schema'),
    capturedBy: params.getAll('by'),
    from: day('from'),
    to: day('to'),
    search: (params.get('q') ?? '').slice(0, 200),
    sort: params.get('sort') === 'oldest_first' ? 'oldest_first' : 'newest_first',
  }
}

export function paramsFromFilters(filters: ScanFilters): URLSearchParams {
  const params = new URLSearchParams()
  const isDefault = filters.status.join() === DEFAULT_FILTERS.status.join()
  if (filters.status.length === 0) params.set('status', 'any')
  else if (!isDefault) filters.status.forEach((s) => params.append('status', s))
  filters.schemas.forEach((s) => params.append('schema', s))
  filters.capturedBy.forEach((s) => params.append('by', s))
  if (filters.from) params.set('from', filters.from)
  if (filters.to) params.set('to', filters.to)
  if (filters.search) params.set('q', filters.search)
  if (filters.sort !== DEFAULT_FILTERS.sort) params.set('sort', filters.sort)
  return params
}

/** The filters as contract 3.18's query. */
export function scanQuery(filters: ScanFilters, buId: string | null): ScanQuery {
  return {
    ...(buId ? { bu_id: buId } : {}),
    ...(filters.status.length ? { review_status: filters.status } : {}),
    ...(filters.schemas.length ? { equipment_type_id: filters.schemas } : {}),
    ...(filters.capturedBy.length ? { captured_by: filters.capturedBy } : {}),
    ...(filters.search ? { q: filters.search } : {}),
    ...(filters.from ? { from: filters.from } : {}),
    ...(filters.to ? { to: filters.to } : {}),
    sort: filters.sort,
  }
}

/** Anything narrowing the list beyond the opening view? (Decides if "Clear all" is useful.) */
export function isFiltered(filters: ScanFilters): boolean {
  return (
    filters.status.join() !== DEFAULT_FILTERS.status.join() ||
    filters.schemas.length > 0 ||
    filters.capturedBy.length > 0 ||
    filters.from !== '' ||
    filters.to !== '' ||
    filters.search !== ''
  )
}
