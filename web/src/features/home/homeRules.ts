import type { Invite } from '../../api/invites'
import type { NeedsYouItemProps } from '../../components/NeedsYouItem'
import { inviteExpired } from '../invites/inviteStatus'
import { istParts } from '../../lib/time'

/** "Good morning, Robert" by the hour in India. */
export function greeting(fullName: string, now: Date = new Date()): string {
  const hour = istParts(now).hour
  const part = hour < 12 ? 'morning' : hour < 18 ? 'afternoon' : 'evening'
  const first = fullName.split(' ')[0] ?? fullName
  return `Good ${part}, ${first}`
}

/** What needs the BU Admin today: expired invites. Empty when nothing is urgent. */
export function buNeedsYou(invites: Invite[], now: Date = new Date()): NeedsYouItemProps[] {
  const expired = invites.filter((i) => inviteExpired(i, now))
  if (expired.length === 0) return []
  return [
    {
      icon: 'users',
      tone: 'navy',
      count: expired.length,
      title: expired.length === 1 ? 'Invite expired' : 'Invites expired',
      text: `${expired.map((i) => i.email).join(', ')} · resend from Technicians`,
      link: { to: '/technicians', label: 'Resend →' },
    },
  ]
}
