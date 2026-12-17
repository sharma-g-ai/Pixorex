import { useState } from 'react'
import { Link, useLocation, useParams } from 'react-router'
import { useScanRecord } from '../../api/scans'
import { Alert } from '../../components/Alert'
import { Badge } from '../../components/Badge'
import { Button } from '../../components/Button'
import { buttonClasses } from '../../components/buttonClasses'
import { Card } from '../../components/Card'
import { PageHeader } from '../../components/layout/PageHeader'
import { formatScanId } from '../../lib/scanId'
import { dateTime } from '../../lib/time'
import { photoList } from './photos'
import { ScanEditForm } from './ScanEditForm'
import { ScanFieldsTable } from './ScanFieldsTable'
import { scanStatus } from './scanFilters'
import { ScanHistoryCard } from './ScanHistoryCard'
import { ScanPhotos } from './ScanPhotos'

/** Route wrapper: the scan id comes from the address (/scans/:scanId). */
export function ScanPage() {
  const { scanId } = useParams()
  if (!scanId) return null
  return <ScanView key={scanId} scanId={scanId} />
}

/**
 * One scan for an admin: photos, its values, a timeline of what happened, and "Edit values"
 * on a submitted scan (contracts 3.4, 3.5, 3.28).
 */
export function ScanView({ scanId }: { scanId: string }) {
  const record = useScanRecord(scanId)
  const [editing, setEditing] = useState(false)
  const [saved, setSaved] = useState(false)
  // Opened from Inventory: go back to the same filters and list.
  const inventory = (useLocation().state as { inventory?: string } | null)?.inventory

  if (record.isPending) return <Card className="m-8">Loading the scan…</Card>
  if (record.isError) return <Card className="m-8">We couldn't load this scan.</Card>

  const scan = record.data
  const status = scanStatus(scan.review_status)
  const canEdit = scan.review_status === 'submitted' && scan.fields.length > 0
  return (
    <>
      <PageHeader
        title={`Scan ${formatScanId(scan.record_no)}`}
        actions={
          <Link to={inventory ?? '/scans'} className={buttonClasses('link')}>
            {inventory ? '← Back to inventory' : '← Back to scans'}
          </Link>
        }
      />
      <div className="flex grow flex-col gap-5 overflow-y-auto px-8 pt-6 pb-8 lg:flex-row lg:items-start">
        <aside className="flex w-full shrink-0 flex-col gap-3 lg:w-95">
          <ScanPhotos photos={photoList(scan.photos)} />
          <Card>
            <dl className="flex flex-col gap-2 text-body-sm">
              <div className="flex justify-between gap-2.5">
                <dt className="text-ink-muted">Status</dt>
                <dd>
                  <Badge tone={status.tone}>{status.label}</Badge>
                </dd>
              </div>
              <Meta term="Type" value={scan.equipment_type_name ?? '—'} />
              <Meta term="Captured by" value={scan.captured_by_name} />
              <Meta term="Captured" value={dateTime(scan.captured_at)} />
              <LocationPath path={scan.location_path} />
            </dl>
          </Card>
        </aside>

        <section className="flex min-w-0 grow flex-col gap-3.5" aria-label="Values">
          {saved && (
            <Alert tone="info" role="status">
              Changes saved.
            </Alert>
          )}
          {editing && canEdit && scan.revision_no !== null ? (
            <ScanEditForm
              // A newer revision starts the form again from its values.
              key={scan.revision_no}
              scanId={scanId}
              revisionNo={scan.revision_no}
              typeId={scan.equipment_type_id}
              fields={scan.fields}
              onCancel={() => setEditing(false)}
              onSaved={() => {
                setEditing(false)
                setSaved(true)
              }}
            />
          ) : (
            <>
              <ScanFieldsTable fields={scan.fields} />
              {canEdit && (
                <div className="flex justify-end">
                  <Button
                    onClick={() => {
                      setSaved(false)
                      setEditing(true)
                    }}
                  >
                    Edit values
                  </Button>
                </div>
              )}
            </>
          )}
          <ScanHistoryCard scanId={scanId} />
        </section>
      </div>
    </>
  )
}

function Meta({ term, value }: { term: string; value: string }) {
  return (
    <div className="flex justify-between gap-2.5">
      <dt className="text-ink-muted">{term}</dt>
      <dd className="text-right font-semibold">{value}</dd>
    </div>
  )
}

/**
 * The saved path ("Plant 04 › Building C › Bin 05", api PATH_SEPARATOR) shown one place per
 * line, biggest first and each one indented under the one above, instead of one long line.
 */
function LocationPath({ path }: { path: string }) {
  const parts = path.split(' › ')
  return (
    <div className="flex flex-col gap-1">
      <dt className="text-ink-muted">Location</dt>
      <dd>
        <ol aria-label={path} className="flex flex-col gap-0.5 font-semibold">
          {parts.map((part, i) => (
            <li
              key={i}
              className="wrap-break-word"
              style={{ paddingLeft: `calc(var(--spacing) * ${i * 3})` }}
            >
              {i > 0 && (
                <span aria-hidden="true" className="mr-1 text-ink-subtle">
                  ↳
                </span>
              )}
              {part}
            </li>
          ))}
        </ol>
      </dd>
    </div>
  )
}
