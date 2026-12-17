import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Invite } from '../../api/invites'
import type { Me } from '../../api/me'
import { DashboardContext } from '../../app/DashboardContext'
import { BuHomePage } from './BuHomePage'
import { buNeedsYou, greeting } from './homeRules'

let invites: Invite[] = []
vi.mock('../../api/businessUnits', () => ({
  useBusinessUnits: () => ({
    data: [{ bu_id: 'p04', name: 'Plant 04', scans_this_month: 112, technician_count: 6 }],
  }),
}))
vi.mock('../../api/auditLog', () => ({
  useAuditLog: () => ({
    isPending: false,
    items: [
      {
        occurred_at: '2026-10-05T09:12:00Z',
        actor_type: 'user',
        actor_name: 'M. Diaz',
        bu_name: 'Plant 04',
        category: 'review',
        summary: 'Submitted Powder Booth Nameplate · REC-91004',
        action: 'scan.submitted',
        object_type: 'scan',
      },
    ],
  }),
}))
vi.mock('../../api/invites', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  useInvites: () => ({ data: invites }),
}))

const now = new Date('2026-10-05T08:00:00Z')
const expiredInvite = {
  invite_id: 'i1',
  email: 'd.ross@ppg.com',
  status: 'expired',
  expires_at: '2026-10-04T08:00:00Z',
} as Invite

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(now)
  invites = [expiredInvite]
})
afterEach(() => vi.useRealTimers())

const page = () =>
  render(
    <MemoryRouter>
      <DashboardContext.Provider
        value={{
          me: { full_name: 'Robert Kowalski' } as Me,
          role: 'bu_admin',
          unit: { bu_id: 'p04', name: 'Plant 04', role: 'bu_admin', is_primary: true },
        }}
      >
        <BuHomePage />
      </DashboardContext.Provider>
    </MemoryRouter>,
  )

describe('home rules', () => {
  it('greets by first name and time of day', () => {
    // By the hour in India: 03:30 UTC is 09:00 IST, 09:30 UTC is 15:00 IST.
    expect(greeting('Robert Kowalski', new Date('2026-10-05T03:30:00Z'))).toBe(
      'Good morning, Robert',
    )
    expect(greeting('Robert Kowalski', new Date('2026-10-05T09:30:00Z'))).toBe(
      'Good afternoon, Robert',
    )
    // 20:00 UTC is already the next morning (01:30) in India.
    expect(greeting('Robert Kowalski', new Date('2026-10-05T20:00:00Z'))).toBe(
      'Good morning, Robert',
    )
  })

  it('lists only what needs attention', () => {
    expect(buNeedsYou([], now)).toEqual([])
    expect(buNeedsYou([expiredInvite], now).map((i) => i.title)).toEqual(['Invite expired'])
  })
})

describe('BU Home (canvas BU 03)', () => {
  it('GIVEN the unit THEN shows its scans and technicians, each a link, and recent activity', () => {
    page()
    expect(screen.getByRole('link', { name: /112\s*scans this month/ })).toHaveAttribute(
      'href',
      '/scans',
    )
    expect(screen.getByRole('link', { name: /6\s*technicians/ })).toHaveAttribute(
      'href',
      '/technicians',
    )
    expect(screen.getByText('Recent activity in Plant 04')).toBeInTheDocument()
    expect(screen.getByText('Submitted Powder Booth Nameplate · REC-91004')).toBeInTheDocument()
  })

  it('GIVEN an expired invite THEN says where to resend it', () => {
    page()
    const invite = within(screen.getByRole('region', { name: 'Invite expired' }))
    expect(invite.getByRole('link', { name: 'Resend →' })).toHaveAttribute('href', '/technicians')
  })

  it('GIVEN no expired invite THEN there is no Needs you card, and nothing about approvals', () => {
    invites = []
    page()
    expect(screen.queryByText('Needs you')).toBeNull()
    expect(screen.queryByText(/waiting|approved|delegated/i)).toBeNull()
  })
})
