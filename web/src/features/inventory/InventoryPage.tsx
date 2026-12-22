import { useEffect, useMemo, type ReactNode } from 'react'
import { useSearchParams } from 'react-router'
import { useBusinessUnits } from '../../api/businessUnits'
import { ApiError } from '../../api/client'
import { useInventory, type Inventory, type InventoryRow } from '../../api/inventory'
import { usePublishedPlaces, type PublishedPlace } from '../../api/locations'
import { useDashboard } from '../../app/DashboardContext'
import { Badge } from '../../components/Badge'
import { buttonClasses } from '../../components/buttonClasses'
import { Card } from '../../components/Card'
import {
  ColumnFilter,
  ColumnHeader,
  ColumnSort,
  DateRangeFilter,
  FilterChips,
  TextSearchFilter,
  type Chip,
} from '../../components/ColumnFilter'
import { DataTable, type Column } from '../../components/DataTable'
import { rangeChip } from '../../components/filterChips'
import { PageHeader } from '../../components/layout/PageHeader'
import { LoadMore } from '../../components/LoadMore'
import { SelectField } from '../../components/SelectField'
import { dateTime, istDay } from '../../lib/time'
import { CountedScansDialog } from './CountedScansDialog'
import {
  DEFAULT_SORT,
  filtersFromParams,
  inventoryQuery,
  isNarrowed,
  NO_FILTERS,
  pathTo,
  sortOf,
  type InventoryFilters,
} from './inventoryFilters'
import { LocationMenu } from './LocationMenu'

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
      // The default order is left out of the address, like any filter that is off.
      if (value && !(key === 'sort' && value === DEFAULT_SORT)) next.set(key, value)
      else next.delete(key)
    }
    setParams(next, { replace: true })
  }
  // The type and the order stay: "clear" is about seeing every scan of the type.
  const clearAll = () => put({ ...NO_FILTERS })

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

  // Types and totals are the same on every page loaded.
  const view = inventory.data?.pages[0]
  const type = view?.types.find((t) => t.equipment_type_id === view.equipment_type_id)
  const placeName = pathTo(places.data ?? [], filters.place)
    .map((p) => p.name)
    .join(' › ')

  return (
    <>
      <PageHeader title="Inventory" />
      <div className="flex grow flex-col gap-4 overflow-y-auto px-8 pt-6 pb-8 *:shrink-0">
        {(unitPicker || (view && type)) && (
          <div className="flex flex-wrap items-end gap-3">
            {unitPicker}
            {view && type && (
              <SelectField
                label="Equipment type"
                className="w-72"
                value={type.equipment_type_id}
                options={view.types.map((t) => ({
                  value: t.equipment_type_id,
                  label: `${t.name} · by ${t.count_field_label}`,
                }))}
                onChange={(e) => put({ type: e.target.value, value: '' })}
              />
            )}
          </div>
        )}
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
            <div className="flex flex-wrap items-center justify-between gap-3">
              <FilterChips
                chips={filterChips(filters, put, type.count_field_label, placeName)}
                onClearAll={clearAll}
              />
              <Totals view={view} countedBy={type.count_field_label} />
            </div>
            <DataTable
              label="Inventory"
              columns={inventoryColumns({
                countedBy: type.count_field_label,
                filters,
                places: places.data ?? [],
                put,
              })}
              rows={inventory.items}
              rowKey={(r) => r.value}
              empty={
                isNarrowed(filters) ? (
                  <>
                    No submitted scans match these filters.{' '}
                    <button type="button" className={buttonClasses('link')} onClick={clearAll}>
                      Clear all filters
                    </button>
                  </>
                ) : (
                  'No submitted scans yet. A scan is counted here as soon as it is submitted.'
                )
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
          // The type on screen, also when the address does not name one. The search and the
          // order are not part of it: a count is always its whole group, newest scan first.
          query={{
            ...(filters.place ? { location_node_id: filters.place } : {}),
            ...(filters.from ? { from: filters.from } : {}),
            ...(filters.to ? { to: filters.to } : {}),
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
    <p
      role="status"
      className="ml-auto flex flex-wrap items-center gap-x-3 gap-y-1.5 text-small text-ink-muted"
    >
      <span>
        <b className="text-ink">{view.values_total}</b> {countedBy}{' '}
        {view.values_total === 1 ? 'value' : 'values'}
      </span>
      <span aria-hidden="true">·</span>
      <span>
        <b className="text-ink">{plural(view.scans_total, 'submitted scan')}</b> counted
      </span>
      {view.not_submitted > 0 && (
        <span>
          <Badge tone="warning">{view.not_submitted} not submitted yet</Badge> not counted
        </span>
      )}
    </p>
  )
}

/** The filters in use, each removable on its own. The order is not a filter, so it has none. */
function filterChips(
  filters: InventoryFilters,
  put: (change: Partial<InventoryFilters>) => void,
  countedBy: string,
  placeName: string,
): Chip[] {
  const chips: Chip[] = []
  if (filters.q)
    chips.push({
      key: 'search',
      text: `${countedBy}: ${filters.q}`,
      onRemove: () => put({ q: '' }),
    })
  if (filters.place)
    chips.push({
      key: 'place',
      // A place of an old link that is not in the tree any more still gets a chip to remove.
      text: `Location: ${placeName || 'Unknown'}`,
      onRemove: () => put({ place: '' }),
    })
  if (filters.from || filters.to)
    chips.push({
      key: 'date',
      text: rangeChip('Last scanned', { from: filters.from, to: filters.to }),
      onRemove: () => put({ from: '', to: '' }),
    })
  return chips
}

const SHOWN_PLACES = 3

interface ColumnsInput {
  countedBy: string
  filters: InventoryFilters
  places: PublishedPlace[]
  put: (change: Partial<InventoryFilters> & { value?: string }) => void
}

/** Each column header sorts and filters its own column, as on Scans. */
function inventoryColumns({
  countedBy,
  filters,
  places,
  put,
}: ColumnsInput): Column<InventoryRow>[] {
  const sortBy = (column: 'count' | 'last_scanned' | 'value') => (direction: 'asc' | 'desc') =>
    put({ sort: `${column}_${direction}` })
  return [
    {
      header: (
        <ColumnHeader label={countedBy}>
          <ColumnSort
            label={countedBy}
            direction={sortOf(filters.sort, 'value')}
            words={{ asc: 'A to Z', desc: 'Z to A' }}
            first="asc"
            onSort={sortBy('value')}
          />
          <ColumnFilter label={countedBy} active={filters.q !== ''}>
            {(close) => (
              <TextSearchFilter
                title={countedBy}
                value={filters.q}
                onChange={(q) => put({ q: q.trim() })}
                onDone={close}
                placeholder="For example B-1023"
                hint="Case and spaces don't matter. Finds every value that contains it."
              />
            )}
          </ColumnFilter>
        </ColumnHeader>
      ),
      width: 1.3,
      cell: (r) => (
        <>
          <button
            type="button"
            className="text-left font-mono font-semibold wrap-break-word hover:underline"
            aria-label={`Show the scans of ${r.value}`}
            onClick={() => put({ value: r.value })}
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
      header: (
        <ColumnHeader label="Count">
          <ColumnSort
            label="Count"
            direction={sortOf(filters.sort, 'count')}
            words={{ asc: 'fewest first', desc: 'most first' }}
            first="desc"
            onSort={sortBy('count')}
          />
        </ColumnHeader>
      ),
      width: '6.5rem',
      cell: (r) => <span className="text-card-title font-bold tabular-nums">{r.count}</span>,
    },
    {
      header: (
        <ColumnHeader label="Location">
          <LocationMenu
            places={places}
            value={filters.place}
            onChange={(place) => put({ place })}
          />
        </ColumnHeader>
      ),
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
      header: (
        <ColumnHeader label="Last scanned">
          <ColumnSort
            label="Last scanned"
            direction={sortOf(filters.sort, 'last_scanned')}
            words={{ asc: 'oldest first', desc: 'newest first' }}
            first="desc"
            onSort={sortBy('last_scanned')}
          />
          <ColumnFilter
            label="Last scanned"
            align="right"
            active={Boolean(filters.from || filters.to)}
          >
            {(close) => (
              <DateRangeFilter
                title="Scanned between"
                value={{ from: filters.from, to: filters.to }}
                onChange={(range) => put(range)}
                onDone={close}
                max={istDay()}
                hint="The day the photos were taken. Only scans in these days are counted. Leave a side empty for no limit."
              />
            )}
          </ColumnFilter>
        </ColumnHeader>
      ),
      width: 1.2,
      // When the newest of its photos was taken on the phone, not when it was submitted.
      cell: (r) => (
        <span className="font-mono text-meta" title="When the latest photo was taken">
          {dateTime(r.last_scanned_at)}
        </span>
      ),
    },
  ]
}
