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
const asked = vi.fn()
const askedScans = vi.fn()
vi.mock('../../api/inventory', () => ({
  useInventory: (buId: string, query: InventoryQuery) => {
    asked(buId, query)
    return {
      data: error ? undefined : { pages: [view] },
      items: error ? [] : view.items,
      isPending: false,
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
          location_path: 'Store › Rack 1',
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
        children: [{ node_id: 'r1', name: 'Rack 1', children: [] }],
      },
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

beforeEach(() => {
  asked.mockReset()
  askedScans.mockReset()
  error = null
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

describe('Inventory for a BU Admin', () => {
  it('GIVEN submitted scans THEN shows one line per batch with its count and places', () => {
    page()
    expect(asked).toHaveBeenLastCalledWith('p04', {})
    const row = screen.getByText('B-1023').closest<HTMLElement>('[role="row"]') ?? document.body
    for (const text of ['B-1023', 'Also written “b-1023”', '12', 'Primer 350', 'Differs'])
      expect(within(row).getByText(text)).toBeInTheDocument()
    expect(within(row).getByText('Store › Rack 1')).toBeInTheDocument()
    expect(within(row).getByText('1 more place')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent(
      '12 scans in 1 group, counted by Batch. 3 not submitted yet, so not counted.',
    )
    expect(screen.queryByLabelText('Unit')).toBeNull()
  })

  it('GIVEN a place and days picked THEN asks for them, and Clear keeps only the type', () => {
    page()
    choose('Equipment type', 't2')
    choose('Location', 'r1')
    choose('Scanned from', '2026-12-05')
    choose('Scanned to', '2026-12-01') // before the start: the start follows
    expect(asked).toHaveBeenLastCalledWith('p04', {
      equipment_type_id: 't2',
      location_node_id: 'r1',
      from: '2026-12-01',
      to: '2026-12-01',
    })
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }))
    expect(address()).toBe('/inventory?type=t2')
  })

  it('GIVEN typing in Search THEN asks once, after a pause', () => {
    vi.useFakeTimers()
    page()
    choose('Search', 'b-1')
    choose('Search', 'b-10')
    expect(address()).toBe('/inventory')
    act(() => void vi.advanceTimersByTime(300))
    expect(asked).toHaveBeenLastCalledWith('p04', { q: 'b-10' })
  })

  it('GIVEN a count opened THEN lists its scans under the same filters, each with a link', () => {
    page('bu_admin', '/inventory?place=r1&q=b-10')
    fireEvent.click(screen.getByRole('button', { name: 'Show the scans of B-1023' }))
    expect(askedScans).toHaveBeenLastCalledWith('p04', 'B-1023', {
      equipment_type_id: 't1',
      location_node_id: 'r1',
    })
    const dialog = within(screen.getByRole('dialog', { name: 'Batch: B-1023' }))
    expect(dialog.getByRole('link', { name: '100 000 004 0' })).toHaveAttribute('href', '/scans/s1')
    fireEvent.click(dialog.getByRole('button', { name: 'Close' }))
    expect(address()).toBe('/inventory?place=r1&q=b-10')
  })

  it('GIVEN no type with a count field THEN says what is missing', () => {
    view = { ...view, types: [], equipment_type_id: null, items: [] }
    page()
    expect(screen.getByText('Nothing to count yet')).toBeInTheDocument()
    expect(screen.queryByRole('table')).toBeNull()
  })

  it('GIVEN a type of another unit in the address THEN drops it', () => {
    error = new ApiError({ type: '/problems/not-found', title: 'Not found', status: 404 } as never)
    page('bu_admin', '/inventory?type=other&place=x&from=2026-12-01')
    expect(address()).toBe('/inventory?from=2026-12-01')
  })
})

describe('Inventory for the Enterprise Admin', () => {
  it('GIVEN another unit picked THEN asks for it, without the first unit’s place', () => {
    page('enterprise_admin', '/inventory?place=r1&from=2026-12-01')
    expect(asked).toHaveBeenLastCalledWith('p04', {
      location_node_id: 'r1',
      from: '2026-12-01',
    })
    choose('Unit', 'p05')
    expect(asked).toHaveBeenLastCalledWith('p05', { from: '2026-12-01' })
  })
})
