import type { InventoryQuery } from '../../api/inventory'
import type { PublishedPlace } from '../../api/locations'

/** Contract 3.29's orders; the first is the default. */
export const SORTS = [
  'count_desc',
  'count_asc',
  'last_scanned_desc',
  'last_scanned_asc',
  'value_asc',
  'value_desc',
] as const
export type InventorySort = (typeof SORTS)[number]
export const DEFAULT_SORT: InventorySort = 'count_desc'

/** The filters kept in the page address; '' = not set. */
export interface InventoryFilters {
  type: string
  place: string
  /** YYYY-MM-DD, Indian days, both ends included. */
  from: string
  to: string
  q: string
  sort: InventorySort
}

const DAY = /^\d{4}-\d{2}-\d{2}$/
export const NO_FILTERS: Omit<InventoryFilters, 'type' | 'sort'> = {
  place: '',
  from: '',
  to: '',
  q: '',
}

export function filtersFromParams(params: URLSearchParams): InventoryFilters {
  const text = (key: string) => params.get(key) ?? ''
  const day = (key: string) => (DAY.test(text(key)) ? text(key) : '')
  const sort = SORTS.find((s) => s === text('sort')) ?? DEFAULT_SORT
  let [from, to] = [day('from'), day('to')]
  // An address typed or kept from before with the days the wrong way round.
  if (from && to && from > to) [from, to] = [to, from]
  return { type: text('type'), place: text('place'), from, to, q: text('q').slice(0, 200), sort }
}

/** The filters as contract 3.29's query; the default sort is left out. */
export function inventoryQuery({
  type,
  place,
  from,
  to,
  q,
  sort,
}: InventoryFilters): InventoryQuery {
  return {
    ...(type ? { equipment_type_id: type } : {}),
    ...(place ? { location_node_id: place } : {}),
    ...(from ? { from } : {}),
    ...(to ? { to } : {}),
    ...(q ? { q } : {}),
    ...(sort !== DEFAULT_SORT ? { sort } : {}),
  }
}

/** Anything hiding scans? The type always shows one of the unit's, and the sort hides nothing. */
export function isNarrowed({ place, from, to, q }: InventoryFilters): boolean {
  return Boolean(place || from || to || q)
}

/** One column's direction under the current sort, for its arrow. */
export function sortOf(
  sort: InventorySort,
  column: 'count' | 'last_scanned' | 'value',
): 'asc' | 'desc' | null {
  if (!sort.startsWith(`${column}_`)) return null
  return sort.endsWith('_asc') ? 'asc' : 'desc'
}

/** The places from the top down to `nodeId`; empty when it is not in the tree. */
export function pathTo(places: PublishedPlace[], nodeId: string): PublishedPlace[] {
  if (!nodeId) return []
  for (const node of places) {
    if (node.node_id === nodeId) return [node]
    const below = pathTo(node.children, nodeId)
    if (below.length) return [node, ...below]
  }
  return []
}
