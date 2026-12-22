import { useMemo, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router'
import type { ExportJob } from '../../api/exports'
import { useScans, type ScanRow } from '../../api/scans'
import { Alert } from '../../components/Alert'
import { Badge } from '../../components/Badge'
import { Button } from '../../components/Button'
import { buttonClasses } from '../../components/buttonClasses'
import { Card } from '../../components/Card'
import {
  CheckListFilter,
  ColumnFilter,
  ColumnHeader,
  DateRangeFilter,
  FilterChips,
  SortToggle,
  TextSearchFilter,
  type Chip,
} from '../../components/ColumnFilter'
import { DataTable, type Column } from '../../components/DataTable'
import { listChip, rangeChip } from '../../components/filterChips'
import { PageHeader } from '../../components/layout/PageHeader'
import { LoadMore } from '../../components/LoadMore'
import { formatScanId } from '../../lib/scanId'
import { dateTime, istDay } from '../../lib/time'
import { ExportDialog } from '../exports/ExportDialog'
import { ExportJobNotice } from '../exports/ExportJobNotice'
import { DOWNLOADED_NOTICE } from '../exports/exportText'
import {
  ALL_STATUSES,
  filtersFromParams,
  isFiltered,
  paramsFromFilters,
  scanQuery,
  scanStatus,
  statusLabels,
  type ScanFilters,
  type StatusFilter,
} from './scanFilters'

interface Option {
  value: string
  label: string
}

interface ScanListProps {
  /** Null: every unit the caller may see. */
  buId: string | null
  showUnit?: boolean
  unitTabs?: ReactNode
  /** Choices of the Equipment type and Captured by filters; without them the column has no filter. */
  schemas?: Option[]
  technicians?: Option[]
  /** The export choice for everything in view, e.g. "All scans in Plant 04". */
  exportAllLabel: string
}

/** The scans table: each column header filters its own column, and the address keeps it. */
export function ScanList({
  buId,
  showUnit,
  unitTabs,
  schemas,
  technicians,
  exportAllLabel,
}: ScanListProps) {
  const [params, setParams] = useSearchParams()
  const filters = useMemo(() => filtersFromParams(params), [params])
  const patch = (change: Partial<ScanFilters>) => {
    const next = paramsFromFilters({ ...filters, ...change })
    const unit = params.get('unit')
    if (unit) next.set('unit', unit)
    setParams(next, { replace: true })
  }
  const scans = useScans(scanQuery(filters, buId))
  const [notice, setNotice] = useState<string | null>(null)
  const [exporting, setExporting] = useState(false)
  const [exportJob, setExportJob] = useState<ExportJob | null>(null)

  const clearAll = () =>
    patch({ status: [], schemas: [], capturedBy: [], from: '', to: '', search: '' })
  const dateRange = { from: filters.from, to: filters.to }
  const unitFilter = buId ? { bu_id: buId } : {}
  const { items } = scans
  const count = `${items.length}${scans.hasNextPage ? '+' : ''} ${items.length === 1 ? 'scan' : 'scans'}`

  const columns: Column<ScanRow>[] = [
    {
      header: (
        <ColumnHeader label="Scan ID">
          <ColumnFilter label="Scan ID" active={filters.search !== ''}>
            {(close) => (
              <TextSearchFilter
                title="Scan ID"
                value={filters.search}
                onChange={(search) => patch({ search })}
                onDone={close}
                placeholder="For example 100 000 039 6"
                hint="Also finds a technician's name or any value on the scan."
              />
            )}
          </ColumnFilter>
        </ColumnHeader>
      ),
      width: 1.5,
      cell: (s) => (
        <Link to={`/scans/${s.scan_id}`} className="font-mono font-semibold hover:underline">
          {formatScanId(s.record_no)}
        </Link>
      ),
    },
    {
      header: (
        <ColumnHeader label="Equipment type">
          {schemas && (
            <ColumnFilter label="Equipment type" active={filters.schemas.length > 0}>
              {(close) => (
                <CheckListFilter
                  title="Equipment type"
                  options={schemas}
                  selected={filters.schemas}
                  onChange={(picked) => patch({ schemas: picked })}
                  onDone={close}
                />
              )}
            </ColumnFilter>
          )}
        </ColumnHeader>
      ),
      width: 1.4,
      cell: (s) => <OneLine text={s.equipment_type_name ?? '—'} />,
    },
    {
      header: (
        <ColumnHeader label="Captured by">
          {technicians && (
            <ColumnFilter label="Captured by" active={filters.capturedBy.length > 0}>
              {(close) => (
                <CheckListFilter
                  title="Captured by"
                  searchable
                  options={technicians}
                  selected={filters.capturedBy}
                  onChange={(capturedBy) => patch({ capturedBy })}
                  onDone={close}
                />
              )}
            </ColumnFilter>
          )}
        </ColumnHeader>
      ),
      width: 1.2,
      cell: (s) => s.captured_by_name,
    },
    {
      header: showUnit ? 'Unit · location' : 'Location',
      width: 1.8,
      cell: (s) => (
        <OneLine text={showUnit ? `${s.bu_name} · ${s.location_path}` : s.location_path} />
      ),
    },
    {
      header: (
        <ColumnHeader label="Date">
          <SortToggle
            label="Date"
            direction={filters.sort}
            onToggle={() =>
              patch({ sort: filters.sort === 'newest_first' ? 'oldest_first' : 'newest_first' })
            }
          />
          <ColumnFilter label="Date" align="right" active={Boolean(filters.from || filters.to)}>
            {(close) => (
              <DateRangeFilter
                title="Date"
                value={dateRange}
                onChange={(range) => patch(range)}
                onDone={close}
                max={istDay()}
                hint="The day the scan was captured. Leave a side empty for no limit."
              />
            )}
          </ColumnFilter>
        </ColumnHeader>
      ),
      width: 1.3,
      cell: (s) => <span className="font-mono text-meta">{dateTime(s.captured_at)}</span>,
    },
    {
      header: (
        <ColumnHeader label="Status">
          <ColumnFilter label="Status" align="right" active={filters.status.length > 0}>
            {(close) => (
              <CheckListFilter
                title="Status"
                options={ALL_STATUSES.map((s) => ({ value: s, label: statusLabels[s] }))}
                selected={filters.status}
                onChange={(status) => patch({ status: status as StatusFilter[] })}
                onDone={close}
              />
            )}
          </ColumnFilter>
        </ColumnHeader>
      ),
      width: 1.3,
      cell: (s) => <StatusCell scan={s} />,
    },
  ]

  return (
    <>
      <PageHeader
        title="Scans"
        actions={
          <Button variant="secondary" onClick={() => setExporting(true)}>
            Export CSV
          </Button>
        }
      />
      <div className="flex grow flex-col gap-4 overflow-y-auto px-8 pt-6 pb-8 *:shrink-0">
        {notice && (
          <Alert tone="info" role="status">
            {notice}
          </Alert>
        )}
        {exportJob && <ExportJobNotice key={exportJob.export_id} job={exportJob} />}
        {unitTabs}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <FilterChips
            chips={filterChips(filters, patch, schemas ?? [], technicians ?? [])}
            onClearAll={clearAll}
          />
          <p role="status" className="ml-auto text-small text-ink-muted">
            {scans.isPending ? '' : count}
          </p>
        </div>
        {scans.isPending ? (
          <Card>Loading scans…</Card>
        ) : scans.isError ? (
          <Card>We couldn't load scans. Please refresh.</Card>
        ) : (
          <>
            <DataTable
              label="Scans"
              columns={columns}
              rows={items}
              rowKey={(s) => s.scan_id}
              empty={
                isFiltered(filters) ? (
                  <>
                    No scans match these filters.{' '}
                    <button type="button" className={buttonClasses('link')} onClick={clearAll}>
                      Clear all filters
                    </button>
                  </>
                ) : (
                  'No submitted scans yet.'
                )
              }
            />
            <LoadMore {...scans} />
          </>
        )}
      </div>
      {exporting && (
        <ExportDialog
          kind="scans"
          title="Export scans to CSV"
          scopes={[
            {
              key: 'submitted',
              label: 'Submitted scans only',
              filters: { ...unitFilter, review_status: 'submitted' },
            },
            { key: 'all', label: exportAllLabel, filters: unitFilter },
          ]}
          note="Every export is recorded in the audit log."
          onClose={() => setExporting(false)}
          onDownloaded={() => {
            setExporting(false)
            setNotice(DOWNLOADED_NOTICE)
          }}
          onQueued={(job) => {
            setExporting(false)
            setExportJob(job)
          }}
        />
      )}
    </>
  )
}

/** The status, and who corrected the scan when an admin's values are the current ones. */
function StatusCell({ scan }: { scan: ScanRow }) {
  const status = scanStatus(scan.review_status)
  return (
    <span className="flex flex-col items-start gap-1">
      <Badge tone={status.tone}>{status.label}</Badge>
      {scan.edited_by_name && (
        <span
          className="text-meta text-ink-subtle"
          title={scan.edited_at ? dateTime(scan.edited_at) : undefined}
        >
          Edited by {scan.edited_by_name}
        </span>
      )}
    </span>
  )
}

/** Cut with an ellipsis; the whole text shows on hover. */
function OneLine({ text }: { text: string }) {
  return (
    <span className="block truncate" title={text}>
      {text}
    </span>
  )
}

/** The filters in use, each removable on its own. */
function filterChips(
  filters: ScanFilters,
  patch: (change: Partial<ScanFilters>) => void,
  schemas: Option[],
  technicians: Option[],
): Chip[] {
  const names = (options: Option[], ids: string[]) =>
    ids.map((id) => options.find((o) => o.value === id)?.label ?? 'Unknown')
  const statuses = filters.status.map((s) => statusLabels[s])
  const chips: Chip[] = []
  if (statuses.length)
    chips.push({
      key: 'status',
      text: listChip('Status', statuses),
      onRemove: () => patch({ status: [] }),
    })
  if (filters.schemas.length)
    chips.push({
      key: 'schema',
      text: listChip('Equipment type', names(schemas, filters.schemas)),
      onRemove: () => patch({ schemas: [] }),
    })
  if (filters.capturedBy.length)
    chips.push({
      key: 'by',
      text: listChip('Captured by', names(technicians, filters.capturedBy)),
      onRemove: () => patch({ capturedBy: [] }),
    })
  if (filters.search)
    chips.push({
      key: 'search',
      text: `Search: ${filters.search}`,
      onRemove: () => patch({ search: '' }),
    })
  if (filters.from || filters.to)
    chips.push({
      key: 'date',
      text: rangeChip('Date', { from: filters.from, to: filters.to }),
      onRemove: () => patch({ from: '', to: '' }),
    })
  return chips
}
