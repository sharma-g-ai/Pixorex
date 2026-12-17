import type { InventoryQuery } from '../../api/inventory'
import type { PublishedPlace } from '../../api/locations'
import type { SelectOption } from '../../components/SelectField'

/** The filters kept in the page address; '' = not set. */
export interface InventoryFilters {
  type: string
  place: string
  /** YYYY-MM-DD, Indian days, both ends included. */
  from: string
  to: string
  q: string
}

const DAY = /^\d{4}-\d{2}-\d{2}$/
export const NO_FILTERS: InventoryFilters = { type: '', place: '', from: '', to: '', q: '' }

export function filtersFromParams(params: URLSearchParams): InventoryFilters {
  const text = (key: string) => params.get(key) ?? ''
  const day = (key: string) => (DAY.test(text(key)) ? text(key) : '')
  return {
    type: text('type'),
    place: text('place'),
    from: day('from'),
    to: day('to'),
    q: text('q').slice(0, 200),
  }
}

/** The filters as contract 3.29's query. */
export function inventoryQuery({ type, place, from, to, q }: InventoryFilters): InventoryQuery {
  return {
    ...(type ? { equipment_type_id: type } : {}),
    ...(place ? { location_node_id: place } : {}),
    ...(from ? { from } : {}),
    ...(to ? { to } : {}),
    ...(q ? { q } : {}),
  }
}

/** Anything hiding scans? The type always shows one of the unit's, so it does not count. */
export function isNarrowed({ place, from, to, q }: InventoryFilters): boolean {
  return Boolean(place || from || to || q)
}

/** Moving one date past the other drags the other along, so the range is never backwards. */
export function withDay(
  { from, to }: Pick<InventoryFilters, 'from' | 'to'>,
  side: 'from' | 'to',
  day: string,
): Pick<InventoryFilters, 'from' | 'to'> {
  if (side === 'from') return { from: day, to: day && to && day > to ? day : to }
  return { to: day, from: day && from && day < from ? day : from }
}

/** The location dropdown: every place, the ones inside another indented under it. */
export function placeOptions(places: PublishedPlace[]): SelectOption[] {
  const walk = (nodes: PublishedPlace[], depth: number): SelectOption[] =>
    nodes.flatMap((n) => [
      { value: n.node_id, label: `${'   '.repeat(depth)}${n.name}` },
      ...walk(n.children, depth + 1),
    ])
  return [{ value: '', label: 'All locations' }, ...walk(places, 0)]
}
