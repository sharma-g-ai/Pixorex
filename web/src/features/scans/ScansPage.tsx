import { useSearchParams } from 'react-router'
import { useBusinessUnits } from '../../api/businessUnits'
import { useEquipmentTypes } from '../../api/equipmentTypes'
import { useTechnicians } from '../../api/technicians'
import { useDashboard } from '../../app/DashboardContext'
import { Tabs } from '../../components/Tabs'
import { ScanList } from './ScanList'

/**
 * The scans an admin may see (contract 3.18): the BU Admin's current unit, or every unit for
 * the Enterprise Admin, who can pick one.
 */
export function ScansPage() {
  const { role, unit } = useDashboard()
  if (role === 'enterprise_admin') return <AllUnitsScans />
  if (!unit?.bu_id) return null
  return <UnitScans key={unit.bu_id} buId={unit.bu_id} unitName={unit.name ?? ''} />
}

/** EA: unit tabs. The unit is kept in the address, so a unit's page can link here. */
function AllUnitsScans() {
  const units = useBusinessUnits()
  const [params, setParams] = useSearchParams()
  const buId = params.get('unit')
  const unitName = units.data?.find((u) => u.bu_id === buId)?.name
  const pick = (key: string) => {
    const next = new URLSearchParams(params)
    if (key === 'all') next.delete('unit')
    else next.set('unit', key)
    setParams(next, { replace: true })
  }
  return (
    <ScanList
      buId={buId}
      showUnit
      exportAllLabel={buId ? `All scans in ${unitName ?? 'this unit'}` : 'All scans in every unit'}
      unitTabs={
        <Tabs
          label="Unit"
          look="pills"
          tabs={[
            { key: 'all', label: 'All units' },
            ...(units.data ?? []).map((u) => ({ key: u.bu_id, label: u.name })),
          ]}
          current={buId ?? 'all'}
          onChange={pick}
        />
      }
    />
  )
}

/** BU Admin: one unit, with its schemas and technicians to filter by. */
function UnitScans({ buId, unitName }: { buId: string; unitName: string }) {
  const types = useEquipmentTypes(buId)
  const technicians = useTechnicians(buId)
  return (
    <ScanList
      buId={buId}
      schemas={(types.data ?? []).map((t) => ({ value: t.type_id, label: t.name }))}
      technicians={(technicians.data ?? []).map((t) => ({ value: t.user_id, label: t.full_name }))}
      exportAllLabel={`All scans in ${unitName}`}
    />
  )
}
