import { describe, expect, it } from 'vitest'
import type { PublishedPlace } from '../../api/locations'
import {
  filtersFromParams,
  inventoryQuery,
  isNarrowed,
  pathTo,
  sortOf,
  SORTS,
  type InventoryFilters,
} from './inventoryFilters'

const read = (address: string) => filtersFromParams(new URLSearchParams(address))
const none: InventoryFilters = { type: '', place: '', from: '', to: '', q: '', sort: 'count_desc' }

describe('filters from the page address', () => {
  it('GIVEN nothing THEN every filter is off and the biggest count comes first', () => {
    expect(read('')).toEqual(none)
  })

  it('GIVEN every filter THEN reads each of them', () => {
    expect(read('type=t&place=p&from=2026-12-01&to=2026-12-05&q=B-1&sort=value_desc')).toEqual({
      type: 't',
      place: 'p',
      from: '2026-12-01',
      to: '2026-12-05',
      q: 'B-1',
      sort: 'value_desc',
    })
  })

  it.each(SORTS)('GIVEN sort=%s THEN keeps it', (sort) => {
    expect(read(`sort=${sort}`).sort).toBe(sort)
  })

  it.each(['price', 'COUNT_DESC', '', 'count'])(
    'GIVEN an unknown sort "%s" THEN uses the default',
    (sort) => {
      expect(read(`sort=${sort}`).sort).toBe('count_desc')
    },
  )

  it.each(['12/01/2026', '2026-1-5', 'yesterday', '2026-12-01T00:00'])(
    'GIVEN a day that is not YYYY-MM-DD ("%s") THEN ignores it',
    (day) => {
      expect(read(`from=${day}&to=${day}`)).toMatchObject({ from: '', to: '' })
    },
  )

  it('GIVEN the days the wrong way round THEN swaps them', () => {
    expect(read('from=2026-12-09&to=2026-12-01')).toMatchObject({
      from: '2026-12-01',
      to: '2026-12-09',
    })
  })

  it('GIVEN only one side THEN the other stays open', () => {
    expect(read('to=2026-12-01')).toMatchObject({ from: '', to: '2026-12-01' })
  })

  it('GIVEN a very long search THEN keeps its first 200 letters, as the API allows', () => {
    expect(read(`q=${'x'.repeat(250)}`).q).toHaveLength(200)
  })
})

describe('the query sent to the API', () => {
  it('GIVEN no filters THEN sends nothing, not even the default sort', () => {
    expect(inventoryQuery(none)).toEqual({})
  })

  it('GIVEN filters and another sort THEN sends each under its contract name', () => {
    expect(
      inventoryQuery({
        type: 't',
        place: 'p',
        from: '2026-12-01',
        to: '2026-12-02',
        q: 'b',
        sort: 'count_asc',
      }),
    ).toEqual({
      equipment_type_id: 't',
      location_node_id: 'p',
      from: '2026-12-01',
      to: '2026-12-02',
      q: 'b',
      sort: 'count_asc',
    })
  })

  it('GIVEN only a sort or a type THEN nothing is narrowed; any other filter narrows', () => {
    expect(isNarrowed({ ...none, type: 't', sort: 'value_asc' })).toBe(false)
    for (const change of [{ place: 'p' }, { from: '2026-12-01' }, { to: '2026-12-01' }, { q: 'b' }])
      expect(isNarrowed({ ...none, ...change })).toBe(true)
  })
})

describe('which way a column sorts', () => {
  it.each([
    ['count_desc', 'count', 'desc'],
    ['count_asc', 'count', 'asc'],
    ['last_scanned_desc', 'last_scanned', 'desc'],
    ['last_scanned_asc', 'last_scanned', 'asc'],
    ['value_asc', 'value', 'asc'],
    ['value_desc', 'value', 'desc'],
  ] as const)('GIVEN %s THEN %s sorts %s and the others not at all', (sort, column, way) => {
    expect(sortOf(sort, column)).toBe(way)
    for (const other of ['count', 'last_scanned', 'value'] as const)
      if (other !== column) expect(sortOf(sort, other)).toBeNull()
  })
})

describe('the path to a place', () => {
  const tree: PublishedPlace[] = [
    {
      node_id: 'site',
      name: 'Site',
      children: [
        {
          node_id: 'store',
          name: 'Store',
          children: [{ node_id: 'rack', name: 'Rack 1', children: [] }],
        },
      ],
    },
    { node_id: 'yard', name: 'Yard', children: [] },
  ]

  it('GIVEN a deep place THEN lists every place from the top down to it', () => {
    expect(pathTo(tree, 'rack').map((p) => p.name)).toEqual(['Site', 'Store', 'Rack 1'])
  })

  it('GIVEN a top place THEN is just that place', () => {
    expect(pathTo(tree, 'yard').map((p) => p.name)).toEqual(['Yard'])
  })

  it('GIVEN no place, or one not in the tree THEN is empty', () => {
    expect(pathTo(tree, '')).toEqual([])
    expect(pathTo(tree, 'gone')).toEqual([])
    expect(pathTo([], 'rack')).toEqual([])
  })
})
