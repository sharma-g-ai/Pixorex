import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../api/client'
import type { Inventory, InventoryQuery } from '../../api/inventory'
import type { Me } from '../../api/me'
import type { DashboardRole } from '../../app/access'
import { DashboardContext } from '../../app/DashboardContext'
import { InventoryPage } from './InventoryPage'

let view: Inventory
let error: ApiError | null
let pending: boolean
const asked = vi.fn()
const askedScans = vi.fn()
vi.mock('../../api/inventory', () => ({
  useInventory: (buId: string, query: InventoryQuery) => {
    asked(buId, query)
    return {
      data: error || pending ? undefined : { pages: [view] },
      items: error || pending ? [] : view.items,
      isPending: pending,
      isError: error !== null,
      error,
      hasNextPage: false,
    }
  },
  useInventoryScans: (buId: string, value: string, query: InventoryQuery) => {
    askedScans(buId, value, query)
    return {
      items: [
        {
          scan_id: 's1',
          record_no: '1000000040',
          value: 'b-1023',
          location_path: 'Site › Store › Rack 1',
          captured_by_name: 'J. Martinez',
          captured_at: '2026-12-10T12:00:00Z',
        },
      ],
      isPending: false,
      isError: false,
      hasNextPage: false,
    }
  },
}))
vi.mock('../../api/locations', () => ({
  usePublishedPlaces: () => ({
    data: [
      {
        node_id: 'store',
        name: 'Store',
        children: [
          { node_id: 'r1', name: 'Rack 1', children: [] },
          { node_id: 'r2', name: 'Rack 2', children: [] },
        ],
      },
      { node_id: 'yard', name: 'Yard', children: [] },
    ],
  }),
}))
vi.mock('../../api/businessUnits', () => ({
  useBusinessUnits: () => ({
    data: [
      { bu_id: 'p04', name: 'Plant 04' },
      { bu_id: 'p05', name: 'Plant 05' },
    ],
    isPending: false,
    isError: false,
  }),
}))

const unit = { bu_id: 'p04', name: 'Plant 04', role: 'bu_admin' as const, is_primary: true }
function Where() {
  const { pathname, search } = useLocation()
  return <span data-testid="address">{pathname + search}</span>
}
const page = (role: DashboardRole = 'bu_admin', path = '/inventory') =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <DashboardContext.Provider
        value={{ me: {} as Me, role, unit: role === 'bu_admin' ? unit : null }}
      >
        <InventoryPage />
        <Where />
      </DashboardContext.Provider>
    </MemoryRouter>,
  )
const choose = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
const address = () => screen.getByTestId('address').textContent
const lastQuery = () => asked.mock.lastCall?.[1] as InventoryQuery
const sortButton = (column: string) =>
  screen.getByRole('button', { name: new RegExp(`^Sort by ${column},`) })
const chips = () =>
  within(screen.queryByRole('list', { name: 'Filters applied' }) ?? document.createElement('ul'))
    .queryAllByRole('listitem')
    .map((li) => li.textContent)
const pickRack1 = () => {
  fireEvent.click(screen.getByRole('button', { name: 'Filter by Location' }))
  fireEvent.mouseEnter(screen.getByRole('menuitem', { name: 'Store' }))
  fireEvent.click(screen.getByRole('menuitem', { name: 'Rack 1' }))
}

beforeEach(() => {
  asked.mockReset()
  askedScans.mockReset()
  error = null
  pending = false
  view = {
    types: [
      { equipment_type_id: 't1', name: 'Paint can', count_field_label: 'Batch' },
      { equipment_type_id: 't2', name: 'Thinner', count_field_label: 'Lot' },
    ],
    equipment_type_id: 't1',
    columns: [{ field_key: 'product', label: 'Product' }],
    values_total: 1,
    scans_total: 12,
    not_submitted: 3,
    items: [
      {
        value: 'B-1023',
        also_written: ['b-1023'],
        count: 12,
        details: { product: 'Primer 350' },
        varies: ['product'],
        places: ['Rack 1', 'Rack 2', 'Rack 3', 'Rack 4'].map((name) => ({
          location_path: `Site › Store › ${name}`,
          count: 3,
        })),
        last_scanned_at: '2026-12-12T12:00:00Z',
      },
    ],
    page: { next_cursor: null },
  }
})
afterEach(() => vi.useRealTimers())

describe('Inventory: what it shows', () => {
  it('GIVEN submitted scans THEN shows batch, count, places and last scan only', () => {
    page()
    expect(asked).toHaveBeenLastCalledWith('p04', {})
    const headers = screen.getAllByRole('columnheader').map((h) => h.textContent)
    expect(headers.map((h) => h?.replace(/[▲▼↕]/g, '').trim())).toEqual([
      'Batch',
      'Count',
      'Location',
      'Last scanned',
    ])
    const row = screen.getByText('B-1023').closest<HTMLElement>('[role="row"]') ?? document.body
    for (const text of ['B-1023', 'Also written “b-1023”', '12', 'Store › Rack 1', '1 more place'])
      expect(within(row).getByText(text)).toBeInTheDocument()
    // Product details are not shown: Inventory is about the counts.
    expect(within(row).queryByText('Primer 350')).toBeNull()
    expect(within(row).queryByText('Differs')).toBeNull()
    expect(screen.getByRole('status')).toHaveTextContent(
      '1 Batch value·12 submitted scans counted3 not submitted yet not counted',
    )
    expect(chips()).toEqual([])
    expect(screen.queryByLabelText('Unit')).toBeNull()
  })

  it('GIVEN several values and nothing waiting THEN the totals say so', () => {
    view = { ...view, values_total: 2, scans_total: 1, not_submitted: 0 }
    page()
    expect(screen.getByRole('status')).toHaveTextContent('2 Batch values·1 submitted scan counted')
    expect(screen.getByRole('status')).not.toHaveTextContent('not submitted')
  })

  it('GIVEN the type picker THEN each type says what it is counted by, and picking one asks for it', () => {
    page()
    const options = within(screen.getByLabelText('Equipment type')).getAllByRole('option')
    expect(options.map((o) => o.textContent)).toEqual(['Paint can · by Batch', 'Thinner · by Lot'])
    choose('Equipment type', 't2')
    expect(asked).toHaveBeenLastCalledWith('p04', { equipment_type_id: 't2' })
  })

  it('GIVEN no submitted scans and no filters THEN says a scan counts once submitted', () => {
    view = { ...view, items: [], values_total: 0, scans_total: 0 }
    page()
    expect(
      screen.getByText(/A scan is counted here as soon as it is submitted/),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Clear all filters' })).toBeNull()
  })

  it('GIVEN no type with a count field THEN says what is missing', () => {
    view = { ...view, types: [], equipment_type_id: null, items: [] }
    page()
    expect(screen.getByText('Nothing to count yet')).toBeInTheDocument()
    expect(screen.queryByRole('table')).toBeNull()
  })

  it('GIVEN the counts are loading or fail THEN says so', () => {
    pending = true
    const { unmount } = page()
    expect(screen.getByText('Loading inventory…')).toBeInTheDocument()
    unmount()
    pending = false
    error = new ApiError({ type: '/problems/internal', title: 'Oops', status: 500 } as never)
    page()
    expect(screen.getByText("We couldn't load inventory. Please refresh.")).toBeInTheDocument()
  })
})

describe('Inventory: sorting, as on Scans', () => {
  it('GIVEN no sort chosen THEN the biggest count comes first and only Count shows an arrow', () => {
    page()
    expect(sortButton('Count')).toHaveTextContent('▼')
    expect(sortButton('Count')).toHaveAccessibleName(
      'Sort by Count, sorted most first. Click for fewest first.',
    )
    expect(sortButton('Batch')).toHaveTextContent('↕')
    expect(sortButton('Last scanned')).toHaveTextContent('↕')
    expect(lastQuery()).not.toHaveProperty('sort')
  })

  it('GIVEN Count clicked twice THEN fewest first, then back to most first (left out of the address)', () => {
    page()
    fireEvent.click(sortButton('Count'))
    expect(lastQuery()).toEqual({ sort: 'count_asc' })
    expect(address()).toBe('/inventory?sort=count_asc')
    expect(sortButton('Count')).toHaveTextContent('▲')
    fireEvent.click(sortButton('Count'))
    expect(lastQuery()).toEqual({})
    expect(address()).toBe('/inventory')
  })

  it('GIVEN Last scanned clicked THEN newest first, and again oldest first', () => {
    page()
    fireEvent.click(sortButton('Last scanned'))
    expect(lastQuery()).toEqual({ sort: 'last_scanned_desc' })
    expect(sortButton('Last scanned')).toHaveTextContent('▼')
    expect(sortButton('Count')).toHaveTextContent('↕')
    fireEvent.click(sortButton('Last scanned'))
    expect(lastQuery()).toEqual({ sort: 'last_scanned_asc' })
    expect(sortButton('Last scanned')).toHaveTextContent('▲')
  })

  it('GIVEN the batch column clicked THEN A to Z, and again Z to A', () => {
    page()
    fireEvent.click(sortButton('Batch'))
    expect(lastQuery()).toEqual({ sort: 'value_asc' })
    expect(sortButton('Batch')).toHaveAccessibleName(
      'Sort by Batch, sorted A to Z. Click for Z to A.',
    )
    fireEvent.click(sortButton('Batch'))
    expect(lastQuery()).toEqual({ sort: 'value_desc' })
  })

  it('GIVEN a sort in the address THEN uses it; an unknown one is ignored', () => {
    const { unmount } = page('bu_admin', '/inventory?sort=last_scanned_asc')
    expect(lastQuery()).toEqual({ sort: 'last_scanned_asc' })
    expect(sortButton('Last scanned')).toHaveTextContent('▲')
    unmount()
    page('bu_admin', '/inventory?sort=price')
    expect(lastQuery()).toEqual({})
  })

  it('GIVEN a sort and filters THEN both go to the API together, and a sort makes no chip', () => {
    page('bu_admin', '/inventory?sort=value_desc&q=b-1')
    expect(lastQuery()).toEqual({ q: 'b-1', sort: 'value_desc' })
    expect(chips()).toEqual(['Batch: b-1✕'])
  })
})

describe('Inventory: filters in the column headers, as on Scans', () => {
  it('GIVEN the batch funnel WHEN typing THEN asks once after a pause, with a chip to remove', () => {
    vi.useFakeTimers()
    page()
    const funnel = screen.getByRole('button', { name: 'Filter by Batch' })
    expect(funnel).not.toHaveAttribute('data-active')
    fireEvent.click(funnel)
    choose('Search Batch', 'b-1')
    choose('Search Batch', 'b-10')
    expect(address()).toBe('/inventory')
    act(() => void vi.advanceTimersByTime(300))
    expect(asked).toHaveBeenLastCalledWith('p04', { q: 'b-10' })
    expect(screen.getByRole('button', { name: 'Filter by Batch' })).toHaveAttribute(
      'data-active',
      'true',
    )
    expect(chips()).toEqual(['Batch: b-10✕'])
    fireEvent.click(screen.getByRole('button', { name: 'Remove filter Batch: b-10' }))
    expect(asked).toHaveBeenLastCalledWith('p04', {})
  })

  it('GIVEN the batch funnel WHEN Done is pressed THEN asks straight away and closes', () => {
    page()
    fireEvent.click(screen.getByRole('button', { name: 'Filter by Batch' }))
    choose('Search Batch', 'M 263')
    fireEvent.click(screen.getByRole('button', { name: 'Done' }))
    expect(lastQuery()).toEqual({ q: 'M 263' })
    expect(screen.queryByRole('dialog', { name: 'Batch filter' })).toBeNull()
  })

  it('GIVEN only spaces in the batch search THEN nothing is filtered', () => {
    page()
    fireEvent.click(screen.getByRole('button', { name: 'Filter by Batch' }))
    choose('Search Batch', '   ')
    fireEvent.click(screen.getByRole('button', { name: 'Done' }))
    expect(lastQuery()).toEqual({})
    expect(chips()).toEqual([])
  })

  it('GIVEN the location funnel THEN its cascading menu picks a place, with a chip to remove', () => {
    page()
    pickRack1()
    expect(lastQuery()).toEqual({ location_node_id: 'r1' })
    expect(address()).toBe('/inventory?place=r1')
    expect(screen.getByRole('button', { name: 'Filter by Location' })).toHaveAttribute(
      'data-active',
      'true',
    )
    expect(chips()).toEqual(['Location: Store › Rack 1✕'])
    fireEvent.click(screen.getByRole('button', { name: 'Remove filter Location: Store › Rack 1' }))
    expect(lastQuery()).toEqual({})
  })

  it('GIVEN "All of" a place THEN counts that place and everything inside it', () => {
    page()
    fireEvent.click(screen.getByRole('button', { name: 'Filter by Location' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Store' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /All of Store/ }))
    expect(lastQuery()).toEqual({ location_node_id: 'store' })
    expect(chips()).toEqual(['Location: Store✕'])
  })

  it('GIVEN a place in the address that is not in the tree THEN its chip still removes it', () => {
    page('bu_admin', '/inventory?place=gone')
    expect(chips()).toEqual(['Location: Unknown✕'])
    fireEvent.click(screen.getByRole('button', { name: 'Remove filter Location: Unknown' }))
    expect(address()).toBe('/inventory')
  })

  it('GIVEN the last scanned funnel THEN From and To narrow the days, with a chip to remove', () => {
    page()
    fireEvent.click(screen.getByRole('button', { name: 'Filter by Last scanned' }))
    const panel = within(screen.getByRole('dialog', { name: 'Last scanned filter' }))
    fireEvent.change(panel.getByLabelText('From'), { target: { value: '2026-12-05' } })
    fireEvent.change(panel.getByLabelText('To'), { target: { value: '2026-12-01' } }) // before From
    expect(lastQuery()).toEqual({ from: '2026-12-01', to: '2026-12-01' })
    fireEvent.change(panel.getByLabelText('To'), { target: { value: '2026-12-09' } })
    expect(lastQuery()).toEqual({ from: '2026-12-01', to: '2026-12-09' })
    expect(chips()).toEqual(['Last scanned: 1 Dec – 9 Dec✕'])
    fireEvent.click(panel.getByRole('button', { name: 'Done' }))
    fireEvent.click(
      screen.getByRole('button', { name: 'Remove filter Last scanned: 1 Dec – 9 Dec' }),
    )
    expect(lastQuery()).toEqual({})
  })

  it('GIVEN only one side of the days THEN the chip and the query say so', () => {
    page('bu_admin', '/inventory?from=2026-12-03')
    expect(lastQuery()).toEqual({ from: '2026-12-03' })
    expect(chips()).toEqual(['Last scanned: from 3 Dec✕'])
  })

  it('GIVEN days the wrong way round in the address THEN asks for them the right way', () => {
    page('bu_admin', '/inventory?from=2026-12-09&to=2026-12-01')
    expect(lastQuery()).toEqual({ from: '2026-12-01', to: '2026-12-09' })
  })

  it('GIVEN every filter at once THEN all go to the API and Clear all keeps the type and the sort', () => {
    page('bu_admin', '/inventory?type=t2&sort=count_asc')
    choose('Equipment type', 't2')
    pickRack1()
    fireEvent.click(screen.getByRole('button', { name: 'Filter by Last scanned' }))
    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-12-01' } })
    fireEvent.click(screen.getByRole('button', { name: 'Done' }))
    fireEvent.click(screen.getByRole('button', { name: 'Filter by Batch' }))
    choose('Search Batch', 'b')
    fireEvent.click(screen.getByRole('button', { name: 'Done' }))
    expect(lastQuery()).toEqual({
      equipment_type_id: 't2',
      location_node_id: 'r1',
      from: '2026-12-01',
      q: 'b',
      sort: 'count_asc',
    })
    expect(chips()).toHaveLength(4) // three chips and Clear all
    fireEvent.click(screen.getByRole('button', { name: 'Clear all' }))
    expect(address()).toBe('/inventory?type=t2&sort=count_asc')
    expect(chips()).toEqual([])
  })

  it('GIVEN filters that match nothing THEN offers to clear them', () => {
    view = { ...view, items: [], values_total: 0, scans_total: 0 }
    page('bu_admin', '/inventory?q=zzz&place=r1')
    expect(screen.getByText(/No submitted scans match these filters/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Clear all filters' }))
    expect(address()).toBe('/inventory')
  })

  it('GIVEN another type picked THEN the open count closes, the filters stay', () => {
    page('bu_admin', '/inventory?place=r1&value=B-1023')
    choose('Equipment type', 't2')
    expect(address()).toBe('/inventory?place=r1&type=t2')
  })

  it('GIVEN a type of another unit in the address THEN drops it', () => {
    error = new ApiError({ type: '/problems/not-found', title: 'Not found', status: 404 } as never)
    page('bu_admin', '/inventory?type=other&place=x&from=2026-12-01')
    expect(address()).toBe('/inventory?from=2026-12-01')
  })
})

describe('Inventory: the scans behind a count', () => {
  it('GIVEN a count opened THEN lists its scans under the same place and days, not the search or sort', () => {
    page('bu_admin', '/inventory?place=r1&from=2026-12-01&q=b-10&sort=value_asc')
    fireEvent.click(screen.getByRole('button', { name: 'Show the scans of B-1023' }))
    expect(askedScans).toHaveBeenLastCalledWith('p04', 'B-1023', {
      equipment_type_id: 't1',
      location_node_id: 'r1',
      from: '2026-12-01',
    })
    const dialog = within(screen.getByRole('dialog', { name: 'Batch: B-1023' }))
    expect(dialog.getByRole('link', { name: '100 000 004 0' })).toHaveAttribute('href', '/scans/s1')
    expect(dialog.getByText('Store › Rack 1')).toBeInTheDocument()
    expect(dialog.getByText('Site')).toBeInTheDocument()
    expect(dialog.getByText('J. Martinez')).toBeInTheDocument()
    expect(dialog.getByText('b-1023')).toBeInTheDocument()
    fireEvent.click(dialog.getByRole('button', { name: 'Close' }))
    expect(address()).toBe('/inventory?place=r1&from=2026-12-01&q=b-10&sort=value_asc')
  })
})

describe('Inventory for the Enterprise Admin', () => {
  it('GIVEN another unit picked THEN asks for it, without the first unit’s place or type', () => {
    page('enterprise_admin', '/inventory?place=r1&type=t1&from=2026-12-01&sort=count_asc')
    expect(asked).toHaveBeenLastCalledWith('p04', {
      equipment_type_id: 't1',
      location_node_id: 'r1',
      from: '2026-12-01',
      sort: 'count_asc',
    })
    choose('Unit', 'p05')
    expect(asked).toHaveBeenLastCalledWith('p05', { from: '2026-12-01', sort: 'count_asc' })
  })
})
