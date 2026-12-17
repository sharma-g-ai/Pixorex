import { useInvites } from '../../api/invites'
import { useBusinessUnits } from '../../api/businessUnits'
import { useDashboard } from '../../app/DashboardContext'
import { Card } from '../../components/Card'
import { NeedsYouItem } from '../../components/NeedsYouItem'
import { PageHeader } from '../../components/layout/PageHeader'
import { StatTile } from '../../components/StatTile'
import { TIME_ZONE } from '../../lib/time'
import { RecentActivityCard } from '../auditLog/RecentActivityCard'
import { buNeedsYou, greeting } from './homeRules'

/** BU Admin home: the unit's numbers, what needs them, and recent activity (canvas BU 03). */
export function BuHomePage() {
  const { me, unit } = useDashboard()
  if (!unit?.bu_id) return null
  return (
    <HomeOfUnit
      key={unit.bu_id}
      buId={unit.bu_id}
      unitName={unit.name ?? ''}
      userName={me.full_name}
    />
  )
}

function HomeOfUnit({
  buId,
  unitName,
  userName,
}: {
  buId: string
  unitName: string
  userName: string
}) {
  const units = useBusinessUnits()
  const invites = useInvites(buId)
  const unit = units.data?.find((u) => u.bu_id === buId)
  const needs = buNeedsYou(invites.data ?? [])
  const today = new Date().toLocaleDateString('en-GB', {
    weekday: 'long',
    day: 'numeric',
    month: 'short',
    timeZone: TIME_ZONE,
  })

  return (
    <>
      <PageHeader title={greeting(userName)} subtitle={`${unitName} · ${today}`} />
      <div className="flex grow flex-col gap-5 overflow-y-auto px-8 pt-6 pb-8 *:shrink-0">
        <div className="grid grid-cols-2 gap-3.5">
          <StatTile value={unit?.scans_this_month ?? '–'} label="scans this month" to="/scans" />
          <StatTile value={unit?.technician_count ?? '–'} label="technicians" to="/technicians" />
        </div>
        {needs.length > 0 && (
          <Card title="Needs you">
            <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2">
              {needs.map((item) => (
                <NeedsYouItem key={item.title} {...item} />
              ))}
            </div>
          </Card>
        )}
        <RecentActivityCard
          buId={buId}
          title={`Recent activity in ${unitName}`}
          hide={['Unit', 'Type']}
        />
      </div>
    </>
  )
}
