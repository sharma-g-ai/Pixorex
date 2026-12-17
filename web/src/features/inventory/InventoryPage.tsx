import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { useSearchParams } from 'react-router'
import { useBusinessUnits } from '../../api/businessUnits'
import { ApiError } from '../../api/client'
import { useInventory, type Inventory, type InventoryRow } from '../../api/inventory'
import { usePublishedPlaces } from '../../api/locations'
import { useDashboard } from '../../app/DashboardContext'
import { Badge } from '../../components/Badge'
import { buttonClasses } from '../../components/buttonClasses'
import { Card } from '../../components/Card'
import { DataTable, type Column } from '../../components/DataTable'
import { PageHeader } from '../../components/layout/PageHeader'
import { LoadMore } from '../../components/LoadMore'
import { SelectField } from '../../components/SelectField'
import { TextField } from '../../components/TextField'
import { dateTime, istDay } from '../../lib/time'
import { CountedScansDialog } from './CountedScansDialog'
import {
  filtersFromParams,
  inventoryQuery,
  isNarrowed,
  NO_FILTERS,
  placeOptions,
  withDay,
  type InventoryFilters,
} from './inventoryFilters'

/**
 * Inventory (contracts 3.29, 3.30): submitted scans of one equipment type, counted per value of
 * its count field, e.g. batch B-1023: 12. A BU Admin sees their current unit; the Enterprise
 * Admin picks one, because every type belongs to one unit.
 */
export function InventoryPage() {
  const { role, unit } = useDashboard()
  if (role === 'enterprise_admin') return <AnyUnitInventory />
  if (!unit?.bu_id) return null
  return <UnitInventory key={unit.bu_id} buId={unit.bu_id} />
}

function AnyUnitInventory() {
  const units = useBusinessUnits()
  const [params, setParams] = useSearchParams()
  if (units.isPending) return <Message>Loading units…</Message>
  if (units.isError) return <Message>We couldn't load the units. Please refresh.</Message>
  const picked = units.data.find((u) => u.bu_id === params.get('unit')) ?? units.data[0]
  if (!picked) return <Message>There are no units yet.</Message>
  return (
    <UnitInventory
      key={picked.bu_id}
      buId={picked.bu_id}
      unitPicker={
        <SelectField
          label="Unit"
          className="w-48"
          value={picked.bu_id}
          options={units.data.map((u) => ({ value: u.bu_id, label: u.name }))}
          // Another unit has its own types and places: only the dates and the search stay.
          onChange={(e) => {
            const next = new URLSearchParams(params)
            for (const key of ['type', 'place', 'value']) next.delete(key)
            next.set('unit', e.target.value)
            setParams(next, { replace: true })
          }}
        />
      }
    />
  )
}

function Message({ children }: { children: string }) {
  return (
    <>
      <PageHeader title="Inventory" />
      <Card className="m-8">{children}</Card>
    </>
  )
}

function UnitInventory({ buId, unitPicker }: { buId: string; unitPicker?: ReactNode }) {
  const [params, setParams] = useSearchParams()
  const filters = useMemo(() => filtersFromParams(params), [params])
  const inventory = useInventory(buId, inventoryQuery(filters))
  const places = usePublishedPlaces(buId)
  const opened = params.get('value')

  const put = (change: Partial<InventoryFilters> & { value?: string }) => {
    const next = new URLSearchParams(params)
    for (const [key, value] of Object.entries(change)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    setParams(next, { replace: true })
  }
  // The type stays: "clear" is about seeing every scan of it.
  const clear = () => put({ ...NO_FILTERS, type: filters.type })

  // The address can name a type or place of another unit (the unit was switched, or an old
  // link): drop them and show this unit.
  const notOurs =
    inventory.error instanceof ApiError &&
    inventory.error.problem.status === 404 &&
    Boolean(filters.type || filters.place)
  useEffect(() => {
    if (!notOurs) return
    setParams(
      (now) => {
        const next = new URLSearchParams(now)
        for (const key of ['type', 'place', 'value']) next.delete(key)
        return next
      },
      { replace: true },
    )
  }, [notOurs, setParams])

  // Types, columns and totals are the same on every page loaded.
  const view = inventory.data?.pages[0]
  const type = view?.types.find((t) => t.equipment_type_id === view.equipment_type_id)

  return (
    <>
      <PageHeader title="Inventory" />
      <div className="flex grow flex-col gap-4 overflow-y-auto px-8 pt-6 pb-8 *:shrink-0">
        <div className="flex flex-wrap items-end gap-3">
          {unitPicker}
          {view && type && (
            <SelectField
              label="Equipment type"
              className="w-56"
              value={type.equipment_type_id}
              options={view.types.map((t) => ({ value: t.equipment_type_id, label: t.name }))}
              onChange={(e) => put({ type: e.target.value, value: '' })}
            />
          )}
          <SelectField
            label="Location"
            className="w-56"
            value={filters.place}
            options={placeOptions(places.data ?? [])}
            onChange={(e) => put({ place: e.target.value })}
          />
          <TextField
            label="Scanned from"
            type="date"
            className="w-40"
            max={istDay()}
            value={filters.from}
            onChange={(e) => put(withDay(filters, 'from', e.target.value))}
          />
          <TextField
            label="Scanned to"
            type="date"
            className="w-40"
            max={istDay()}
            value={filters.to}
            onChange={(e) => put(withDay(filters, 'to', e.target.value))}
          />
          <SearchBox value={filters.q} onSearch={(q) => put({ q })} />
          {isNarrowed(filters) && (
            <button type="button" className={`h-10.5 ${buttonClasses('link')}`} onClick={clear}>
              Clear filters
            </button>
          )}
        </div>
        {inventory.isPending ? (
          <Card>Loading inventory…</Card>
        ) : inventory.isError ? (
          <Card>We couldn't load inventory. Please refresh.</Card>
        ) : !view || !type ? (
          <Card title="Nothing to count yet">
            <p className="text-body text-ink-muted">
              Inventory counts scans by one field of their equipment type, such as the batch number.
              This unit has no published type with “Count scans by this field” switched on.
            </p>
          </Card>
        ) : (
          <>
            <Totals view={view} countedBy={type.count_field_label} />
            <DataTable
              label="Inventory"
              columns={inventoryColumns(view, type.count_field_label, (value) => put({ value }))}
              rows={inventory.items}
              rowKey={(r) => r.value}
              empty={
                isNarrowed(filters)
                  ? 'No submitted scans match these filters.'
                  : 'No submitted scans yet. A scan is counted here as soon as it is submitted.'
              }
            />
            <LoadMore {...inventory} />
          </>
        )}
      </div>
      {opened && type && (
        <CountedScansDialog
          buId={buId}
          value={opened}
          countedBy={type.count_field_label}
          // The type on screen, also when the address does not name one.
          query={{
            ...inventoryQuery({ ...filters, q: '' }),
            equipment_type_id: type.equipment_type_id,
          }}
          onClose={() => put({ value: '' })}
        />
      )}
    </>
  )
}

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`

function Totals({ view, countedBy }: { view: Inventory; countedBy: string }) {
  return (
    <p role="status" className="text-small text-ink-muted">
      <b className="text-ink">{plural(view.scans_total, 'scan')}</b> in{' '}
      <b className="text-ink">{plural(view.values_total, 'group')}</b>, counted by {countedBy}.
      {view.not_submitted > 0 && ` ${view.not_submitted} not submitted yet, so not counted.`}
    </p>
  )
}

const SHOWN_PLACES = 3

function inventoryColumns(
  view: Inventory,
  countedBy: string,
  open: (value: string) => void,
): Column<InventoryRow>[] {
  return [
    {
      header: countedBy,
      width: 1.3,
      cell: (r) => (
        <>
          <button
            type="button"
            className="text-left font-mono font-semibold wrap-break-word hover:underline"
            aria-label={`Show the scans of ${r.value}`}
            onClick={() => open(r.value)}
          >
            {r.value}
          </button>
          {r.also_written.length > 0 && (
            <span className="block text-meta text-ink-subtle">
              Also written {r.also_written.map((w) => `“${w}”`).join(', ')}
            </span>
          )}
        </>
      ),
    },
    {
      header: 'Count',
      width: '4.5rem',
      align: 'right',
      cell: (r) => <span className="text-card-title font-bold">{r.count}</span>,
    },
    ...view.columns.map((c): Column<InventoryRow> => ({
      header: c.label,
      width: 1.2,
      cell: (r) => (
        <span className="flex flex-wrap items-center gap-1.5">
          {r.details[c.field_key] ?? '—'}
          {r.varies.includes(c.field_key) && (
            <span title="Its scans have different values here. The latest scan's is shown.">
              <Badge tone="warning">Differs</Badge>
            </span>
          )}
        </span>
      ),
    })),
    {
      header: 'Where',
      width: 1.7,
      cell: (r) => (
        <ul className="flex flex-col gap-0.5 text-small">
          {r.places.slice(0, SHOWN_PLACES).map((p) => (
            <li key={p.location_path} className="flex gap-2">
              <span className="min-w-0 truncate" title={p.location_path}>
                {p.location_path.split(' › ').slice(-2).join(' › ')}
              </span>
              <b>{p.count}</b>
            </li>
          ))}
          {r.places.length > SHOWN_PLACES && (
            <li className="text-ink-subtle">
              {plural(r.places.length - SHOWN_PLACES, 'more place')}
            </li>
          )}
        </ul>
      ),
    },
    {
      header: 'Last scanned',
      width: 1.1,
      cell: (r) => <span className="font-mono text-meta">{dateTime(r.last_scanned_at)}</span>,
    },
  ]
}

/** Asks after a short pause, so each key is not a request. */
function SearchBox({ value, onSearch }: { value: string; onSearch: (q: string) => void }) {
  const [text, setText] = useState(value)
  const [shown, setShown] = useState(value)
  // Cleared (or changed) from outside: the box follows the address.
  if (shown !== value) {
    setShown(value)
    setText(value)
  }
  useEffect(() => {
    if (text.trim() === value) return
    const timer = setTimeout(() => onSearch(text.trim()), 300)
    return () => clearTimeout(timer)
  }, [text, value, onSearch])
  return (
    <TextField
      label="Search"
      type="search"
      className="w-56"
      maxLength={200}
      placeholder="Batch, product…"
      value={text}
      onChange={(e) => setText(e.target.value)}
    />
  )
}
