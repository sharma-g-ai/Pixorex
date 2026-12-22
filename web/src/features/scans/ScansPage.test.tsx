import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Me } from '../../api/me'
import type { ScanQuery, ScanRow } from '../../api/scans'
import type { DashboardRole } from '../../app/access'
import { DashboardContext } from '../../app/DashboardContext'
import { ScansPage } from './ScansPage'

let items: ScanRow[]
const asked = vi.fn()
vi.mock('../../api/scans', () => ({
  useScans: (query: ScanQuery) => {
    asked(query)
    return { items, isPending: false, isError: false, hasNextPage: false }
  },
}))
vi.mock('../../api/businessUnits', () => ({
  useBusinessUnits: () => ({ data: [{ bu_id: 'p04', name: 'Plant 04' }] }),
}))
vi.mock('../../api/equipmentTypes', () => ({
  useEquipmentTypes: () => ({ data: [{ type_id: 't1', name: 'Paint can' }] }),
}))
vi.mock('../../api/technicians', () => ({
  useTechnicians: () => ({ data: [{ user_id: 'jm', full_name: 'J. Martinez' }] }),
}))
vi.mock('../../api/exports', () => ({ useCreateExport: () => ({ mutateAsync: vi.fn() }) }))

const scan: ScanRow = {
  scan_id: 's1',
  record_no: '1000000040',
  bu_id: 'p04',
  bu_name: 'Plant 04',
  equipment_type_name: 'Paint can',
  captured_by_name: 'J. Martinez',
  location_path: 'Bldg C › Bin 05',
  processing_status: 'extracted',
  review_status: 'submitted',
  captured_at: '2026-10-03T12:00:00Z',
  submitted_at: '2026-10-03T12:05:00Z',
  edited_by_name: 'Bo Plant04',
  edited_at: '2026-10-04T12:00:00Z',
}
const unit = { bu_id: 'p04', name: 'Plant 04', role: 'bu_admin' as const, is_primary: true }

function Where() {
  return <span data-testid="address">{useLocation().search}</span>
}
const page = (role: DashboardRole, path = '/scans') =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <DashboardContext.Provider
        value={{ me: {} as Me, role, unit: role === 'bu_admin' ? unit : null }}
      >
        <ScansPage />
        <Where />
      </DashboardContext.Provider>
    </MemoryRouter>,
  )
const table = () => within(screen.getByRole('table', { name: 'Scans' }))
const filterBy = (name: string) =>
  fireEvent.click(screen.getByRole('button', { name: `Filter by ${name}` }))

beforeEach(() => {
  asked.mockReset()
  items = [scan]
})

describe('Scans for a BU Admin (contract 3.18)', () => {
  it('GIVEN the page THEN asks for the unit’s submitted scans and links each one', () => {
    page('bu_admin')
    expect(asked).toHaveBeenLastCalledWith({
      bu_id: 'p04',
      review_status: ['submitted'],
      sort: 'newest_first',
    })
    expect(table().getByRole('link', { name: '100 000 004 0' })).toHaveAttribute(
      'href',
      '/scans/s1',
    )
    expect(table().getByText('Submitted')).toBeInTheDocument()
    expect(table().getByText('Edited by Bo Plant04')).toBeInTheDocument()
    expect(screen.queryByRole('tablist')).toBeNull() // one unit: no unit tabs
  })

  it('GIVEN a technician ticked THEN the list and the address are filtered by them', () => {
    page('bu_admin')
    filterBy('Captured by')
    fireEvent.click(screen.getByRole('checkbox', { name: 'J. Martinez' }))
    expect(asked).toHaveBeenLastCalledWith(expect.objectContaining({ captured_by: ['jm'] }))
    expect(screen.getByTestId('address')).toHaveTextContent('by=jm')
    expect(screen.getByText('Captured by: J. Martinez')).toBeInTheDocument()
  })

  it('GIVEN an equipment type ticked THEN the column, filter and chip all say Equipment type', () => {
    page('bu_admin')
    expect(screen.getByRole('columnheader', { name: /Equipment type/ })).toBeInTheDocument()
    expect(screen.queryByText(/Schema/)).toBeNull()
    filterBy('Equipment type')
    fireEvent.click(screen.getByRole('checkbox', { name: 'Paint can' }))
    expect(asked).toHaveBeenLastCalledWith(expect.objectContaining({ equipment_type_id: ['t1'] }))
    expect(screen.getByText('Equipment type: Paint can')).toBeInTheDocument()
  })

  it('GIVEN the Status chip removed THEN every status is listed, also scans not submitted', () => {
    items = [{ ...scan, review_status: null, equipment_type_name: null, edited_by_name: null }]
    page('bu_admin')
    fireEvent.click(screen.getByRole('button', { name: 'Remove filter Status: Submitted' }))
    expect(asked).toHaveBeenLastCalledWith({ bu_id: 'p04', sort: 'newest_first' })
    expect(table().getByText('Not submitted')).toBeInTheDocument()
  })

  it('GIVEN no scans THEN says so, with a way out when filters are on', () => {
    items = []
    page('bu_admin', '/scans?q=zzz')
    expect(screen.getByText(/No scans match these filters/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Clear all filters' }))
    expect(asked).toHaveBeenLastCalledWith({ bu_id: 'p04', sort: 'newest_first' })
  })
})

describe('Scans for the Enterprise Admin', () => {
  it('GIVEN a unit picked THEN the list asks for it, and filtering keeps it', () => {
    page('enterprise_admin')
    expect(asked).toHaveBeenLastCalledWith({
      review_status: ['submitted'],
      sort: 'newest_first',
    })
    expect(table().getByText('Plant 04 · Bldg C › Bin 05')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: 'Plant 04' }))
    fireEvent.click(screen.getByRole('button', { name: /Sort by Date/ }))
    expect(asked).toHaveBeenLastCalledWith({
      bu_id: 'p04',
      review_status: ['submitted'],
      sort: 'oldest_first',
    })
  })

  it('GIVEN a link from a unit’s page THEN opens on that unit', () => {
    page('enterprise_admin', '/scans?unit=p04')
    expect(screen.getByRole('tab', { name: 'Plant 04' })).toHaveAttribute('aria-selected', 'true')
    expect(asked).toHaveBeenLastCalledWith(expect.objectContaining({ bu_id: 'p04' }))
  })

  it('GIVEN Export THEN offers submitted scans or all, never approved ones', () => {
    page('enterprise_admin')
    fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }))
    expect(screen.getByLabelText('Submitted scans only')).toBeChecked()
    expect(screen.getByLabelText('All scans in every unit')).toBeInTheDocument()
    expect(screen.queryByLabelText(/Approved/)).toBeNull()
  })
})
