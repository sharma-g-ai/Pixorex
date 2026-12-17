import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../api/client'
import type { RecordField, ScanRecord } from '../../api/scans'
import { ScanView } from './ScanPage'

const editScan = vi.fn()
let record: ScanRecord
vi.mock('../../api/scans', () => ({
  useScanRecord: () => ({ data: record, isPending: false, isError: false }),
  useScanHistory: () => ({
    isPending: false,
    isError: false,
    data: {
      events: [
        {
          kind: 'submitted',
          at: '2026-10-03T11:45:00Z',
          title: 'Submitted by J. Martinez',
          detail: null,
        },
        {
          kind: 'edited',
          at: '2026-10-04T15:15:00Z',
          title: 'Edited by Bo Plant04',
          detail: 'Batch: B1 → B2',
        },
      ],
    },
  }),
  useEditScan: () => ({ mutateAsync: editScan, isPending: false }),
}))

const askedValues = vi.fn()
vi.mock('../../api/inventory', () => ({
  useCountValues: (typeId: string | null, typed: string) => {
    askedValues(typeId, typed)
    return { data: [{ value: 'P9000', count: 4 }] }
  },
}))

const field = (over: Partial<RecordField>): RecordField => ({
  field_key: 'product',
  label: 'Product code',
  data_type: 'text',
  options: null,
  is_required: true,
  is_primary_key: true,
  ai_value: 'P8234',
  confidence: 0.95,
  flag_reasons: [],
  value: 'P8234',
  verification_state: 'accepted',
  unreadable_reason: null,
  note: null,
  ...over,
})
const batch = field({
  field_key: 'batch',
  label: 'Batch',
  is_required: false,
  is_primary_key: false,
  ai_value: 'B1',
  confidence: 0.42,
  flag_reasons: ['low_confidence'],
  value: 'B2',
  verification_state: 'corrected',
})

const page = () =>
  render(
    <MemoryRouter>
      <ScanView scanId="s1" />
    </MemoryRouter>,
  )
const table = () => within(screen.getByRole('table', { name: 'Extracted fields' }))
const startEditing = () => fireEvent.click(screen.getByRole('button', { name: 'Edit values' }))
const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
const save = () => screen.getByRole('button', { name: 'Save changes' })

beforeEach(() => {
  editScan.mockReset().mockResolvedValue({ revision_no: 3 })
  record = {
    scan_id: 's1',
    record_no: '1000000040',
    bu_id: 'p04',
    equipment_type_id: 't1',
    equipment_type_name: 'Paint can',
    location_path: 'Building C › Bin 05',
    captured_by_name: 'J. Martinez',
    captured_at: '2026-10-03T11:40:00Z',
    processing_status: 'extracted',
    review_status: 'submitted',
    revision_no: 2,
    photos: [],
    fields: [field({}), batch],
  }
})

describe('Scan page', () => {
  it('GIVEN a submitted scan THEN shows its values, and there is nothing to approve', () => {
    page()
    expect(screen.getByRole('heading', { name: 'Scan 100 000 004 0' })).toBeInTheDocument()
    expect(screen.getByText('Submitted')).toBeInTheDocument()
    expect(table().getByText('B2')).toBeInTheDocument()
    expect(table().getByText('B1')).toHaveClass('line-through') // what the AI read
    expect(table().getByText('95% confidence')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Approve|Reject|Override/ })).toBeNull()
  })

  it('GIVEN a scan THEN its location shows one place per line, biggest first', () => {
    page()
    const list = screen.getByRole('list', { name: 'Building C › Bin 05' })
    expect(
      within(list)
        .getAllByRole('listitem')
        .map((li) => li.textContent),
    ).toEqual(['Building C', '↳Bin 05'])
  })

  it('GIVEN a submitted and edited scan THEN the timeline shows both, oldest first', () => {
    page()
    const events = within(screen.getByRole('list', { name: 'History' })).getAllByRole('listitem')
    expect(events[0]).toHaveTextContent('Submitted by J. Martinez')
    expect(events[1]).toHaveTextContent('Edited by Bo Plant04Batch: B1 → B2')
  })

  it('GIVEN a scan not submitted yet THEN shows what the AI read, and it cannot be edited', () => {
    record = {
      ...record,
      review_status: null,
      revision_no: null,
      fields: [field({ value: null, verification_state: null })],
    }
    page()
    expect(screen.getByText('Not submitted')).toBeInTheDocument()
    expect(table().getByText('P8234')).toBeInTheDocument()
    expect(table().getByText('Not checked yet')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Edit values' })).toBeNull()
  })
})

describe('Edit values (contract 3.5)', () => {
  it('GIVEN one value changed THEN only that field is sent, with the revision on screen', async () => {
    page()
    startEditing()
    expect(save()).toBeDisabled() // nothing changed yet
    type('Batch', ' B3 ')
    fireEvent.click(save())
    expect(await screen.findByText('Changes saved.')).toBeInTheDocument()
    expect(editScan).toHaveBeenCalledWith({
      body: { revision_no: 2, fields: [{ field_key: 'batch', value: 'B3' }] },
      idempotencyKey: expect.any(String),
    })
  })

  it('GIVEN a value cleared THEN it is sent as empty', async () => {
    page()
    startEditing()
    type('Batch', '')
    fireEvent.click(save())
    await waitFor(() => expect(editScan).toHaveBeenCalled())
    expect(editScan.mock.calls[0]?.[0].body.fields).toEqual([{ field_key: 'batch', value: null }])
  })

  it('GIVEN the field scans are counted by is emptied THEN it cannot be saved', () => {
    page()
    startEditing()
    type('Product code *', '  ')
    expect(screen.getByText(/Scans are counted by this field/)).toBeInTheDocument()
    expect(save()).toBeDisabled()
  })

  it('GIVEN someone else changed the scan first THEN the message shows and the typing stays', async () => {
    const detail = 'Someone changed this scan since you opened it. Reload it first.'
    editScan.mockRejectedValueOnce(
      new ApiError({ type: '/problems/invalid-state', title: 'Conflict', status: 409, detail }),
    )
    page()
    startEditing()
    type('Batch', 'B3')
    fireEvent.click(save())
    expect(await screen.findByText(detail)).toBeInTheDocument()
    expect(screen.getByLabelText('Batch')).toHaveValue('B3')
  })

  it('GIVEN the field scans are counted by THEN offers the values already used', () => {
    page()
    startEditing()
    type('Product code *', 'P9')
    expect(askedValues).toHaveBeenLastCalledWith('t1', 'P9')
    const box = screen.getByLabelText('Product code *')
    const list = document.getElementById(box.getAttribute('list') ?? '')
    expect(list?.querySelector('option')).toHaveValue('P9000')
    expect(screen.getByLabelText('Batch')).not.toHaveAttribute('list')
  })

  it('GIVEN a dropdown whose value is not a choice THEN the value stays selected', () => {
    record = {
      ...record,
      fields: [{ ...batch, data_type: 'dropdown', options: ['Red', 'Blue'], value: 'Green' }],
    }
    page()
    startEditing()
    expect(screen.getByLabelText('Batch')).toHaveValue('Green')
  })
})

describe('Photos', () => {
  const withPhotos = (...urls: string[]) => {
    record = {
      ...record,
      photos: urls.map((url, i) => ({
        photo_no: i + 1,
        url,
      })) as unknown as typeof record.photos,
    }
  }

  it('GIVEN a photo that fails to load THEN a message replaces the broken image', () => {
    withPhotos('http://minio/1.jpg')
    page()
    expect(screen.getByRole('status')).toHaveTextContent('Loading image…')
    fireEvent.error(screen.getByAltText('Image 1 of 1'))
    expect(screen.getByRole('alert')).toHaveTextContent("We couldn't load this image")
  })

  it('GIVEN photos WHEN one is clicked THEN it opens over the page, not in a new tab', () => {
    withPhotos('http://minio/1.jpg', 'http://minio/2.jpg')
    page()
    expect(document.querySelector('a[target="_blank"]')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Open image 1 of 2' }))
    const viewer = within(screen.getByRole('dialog', { name: 'Image 1 of 2' }))
    fireEvent.click(viewer.getByRole('button', { name: 'Next image' }))
    expect(screen.getByRole('dialog', { name: 'Image 2 of 2' })).toBeInTheDocument()
  })
})
