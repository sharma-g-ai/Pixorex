import { Card } from '../../components/Card'
import { NeedsYouItem } from '../../components/NeedsYouItem'
import type { NeedsYou } from './unitSummary'

/** The EA "Needs you" panel (canvas: EA 03). */
export function NeedsYouPanel({ withoutBuAdmin }: NeedsYou) {
  return (
    <Card title="Needs you">
      <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2">
        <NeedsYouItem
          icon="grid"
          tone="navy"
          count={withoutBuAdmin}
          title="Units without a BU Admin"
          text="Until then, nobody there manages technicians or equipment types."
          link={{ to: '/overview/units-without-bu-admin', label: 'View details →' }}
        />
      </div>
    </Card>
  )
}
