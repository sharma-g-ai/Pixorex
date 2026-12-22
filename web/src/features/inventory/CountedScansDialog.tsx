import { Link, useLocation } from 'react-router'
import { useInventoryScans, type CountedScan, type InventoryQuery } from '../../api/inventory'
import { Button } from '../../components/Button'
import { DataTable, type Column } from '../../components/DataTable'
import { Dialog } from '../../components/Dialog'
import { LoadMore } from '../../components/LoadMore'
import { formatScanId } from '../../lib/scanId'
import { dateTime } from '../../lib/time'

interface CountedScansDialogProps {
  buId: string
  value: string
  countedBy: string
  /** The search is not part of it: a count is always the whole group. */
  query: Omit<InventoryQuery, 'q'>
  onClose: () => void
}

/** The scans behind one count, newest first, beside the Inventory list (contract 3.30). */
export function CountedScansDialog(props: CountedScansDialogProps) {
  const { buId, value, countedBy, query, onClose } = props
  const scans = useInventoryScans(buId, value, query)
  const { pathname, search } = useLocation()
  const columns: Column<CountedScan>[] = [
    {
      header: 'Scan',
      width: 1.3,
      cell: (s) => (
        <Link
          to={`/scans/${s.scan_id}`}
          state={{ inventory: `${pathname}${search}` }}
          className="font-mono font-semibold text-ink hover:underline"
        >
          {formatScanId(s.record_no)}
        </Link>
      ),
    },
    {
      header: 'Scanned',
      cell: (s) => <span className="font-mono text-meta">{dateTime(s.captured_at)}</span>,
    },
    {
      header: 'Where',
      width: 1.4,
      cell: (s) => {
        const parts = s.location_path.split(' › ')
        return (
          <>
            {parts.length > 1 ? parts.slice(1).join(' › ') : s.location_path}
            {parts.length > 1 && (
              <span className="block text-meta text-ink-subtle">{parts[0]}</span>
            )}
          </>
        )
      },
    },
    { header: 'Technician', cell: (s) => s.captured_by_name },
    {
      header: 'As written',
      cell: (s) => <span className="font-mono">{s.value}</span>,
    },
  ]
  return (
    <Dialog
      look="side"
      title={`${countedBy}: ${value}`}
      onClose={onClose}
      footer={
        <Button variant="secondary" onClick={onClose}>
          Close
        </Button>
      }
    >
      {scans.isPending ? (
        'Loading scans…'
      ) : scans.isError ? (
        "We couldn't load these scans. Please try again."
      ) : (
        <div className="flex flex-col gap-4">
          <p className="text-small text-ink-muted">
            {scans.items.length}
            {scans.hasNextPage ? '+' : ''} {scans.items.length === 1 ? 'scan' : 'scans'}, newest
            first. Open a scan to see its photos, values and history.
          </p>
          <DataTable
            label="Scans counted"
            columns={columns}
            rows={scans.items}
            rowKey={(s) => s.scan_id}
            empty="No scans here under these filters any more."
          />
          <LoadMore {...scans} />
        </div>
      )}
    </Dialog>
  )
}
